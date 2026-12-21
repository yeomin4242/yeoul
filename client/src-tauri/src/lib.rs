mod offline;
mod voice_recovery;
use voice_recovery::VoiceRecoveryCache;
mod backups;
mod permissions;
mod suggestions;
mod calendar;
mod documents;
mod exports;
mod recordings;
use base64::Engine;
use futures_util::{SinkExt, StreamExt};
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use std::{
    ffi::{c_char, CStr},
    sync::{
        atomic::{AtomicBool, Ordering},
        Arc, Mutex, OnceLock,
    },
    time::Duration,
};
use tauri::{Emitter, Manager};
use tokio::sync::mpsc;
use tokio_tungstenite::{
    connect_async,
    tungstenite::{client::IntoClientRequest, http::HeaderValue, Message},
};

mod library;
mod api_protocol;
mod placement;
mod settings;
mod shortcuts;
mod screens;
mod state;
mod tray;

use settings::{
    automatic_language_acknowledged, credential, profile_acknowledged, summary_profile, validate,
    validate_preparation_start, PreparationStart, Settings,
};
#[cfg(test)]
use settings::{PersonalContext, ReferenceDocument, LANGUAGES};
use state::{
    merge_sources, next_speaker_floor, saving_acknowledged, status_restarts_source,
    terminal_source_error, AppState, Clock, Control, Inner, NativeEvent, Snapshot,
};

const AUDIO_CAPACITY: usize = 20;
static BRIDGE: OnceLock<Mutex<Option<mpsc::Sender<NativeEvent>>>> = OnceLock::new();
static OVERFLOW: AtomicBool = AtomicBool::new(false);

pub(crate) fn hex_lower(bytes: impl AsRef<[u8]>) -> String {
    bytes.as_ref().iter().map(|b| format!("{b:02x}")).collect()
}
extern "C" {
    fn audio_start(
        mic: i32,
        system: i32,
        cb: extern "C" fn(i32, *const u8, i32, f32, *const c_char),
    ) -> i32;
    fn audio_stop();
    fn audio_is_stopped() -> i32;
    fn audio_set_microphone(enabled: i32);
    fn audio_set_system(enabled: i32);
}
static SOURCE_GENERATIONS: [std::sync::atomic::AtomicU64; 2] = [
    std::sync::atomic::AtomicU64::new(0),
    std::sync::atomic::AtomicU64::new(0),
];
trait NativeCapture: Send + Sync {
    fn start(&self, mic: bool, system: bool) -> i32;
    fn stop(&self);
    fn is_stopped(&self) -> bool;
    fn set_source(&self, source: usize, enabled: bool);
}
struct MacCapture;
impl NativeCapture for MacCapture {
    fn start(&self, mic: bool, system: bool) -> i32 {
        unsafe { audio_start(mic as i32, system as i32, native_callback) }
    }
    fn stop(&self) {
        unsafe { audio_stop() };
    }
    fn is_stopped(&self) -> bool {
        unsafe { audio_is_stopped() != 0 }
    }
    fn set_source(&self, source: usize, enabled: bool) {
        unsafe {
            if source == 0 {
                audio_set_microphone(enabled as i32)
            } else {
                audio_set_system(enabled as i32)
            }
        }
    }
}
#[derive(Clone)]
struct Timing {
    retry_base: Duration,
    recovery_window: Duration,
    healthy_interval: Duration,
    stop_timeout: Duration,
    tick: Duration,
}
impl Default for Timing {
    fn default() -> Self {
        Self {
            retry_base: Duration::from_secs(2),
            recovery_window: Duration::from_secs(120),
            healthy_interval: Duration::from_secs(30),
            stop_timeout: Duration::from_secs(5),
            tick: Duration::from_millis(100),
        }
    }
}
#[derive(Clone)]
enum ScreenLifecycle {
    Context {
        meeting_id: String,
        session_id: String,
        endpoint: String,
        token: String,
    },
    Phase(Value),
    Clear,
}
#[derive(Clone)]
struct SessionRuntime {
    events: Arc<dyn Fn(&str, Value) + Send + Sync>,
    native: Arc<dyn NativeCapture>,
    timing: Timing,
    app: Option<tauri::AppHandle>,
    screens: Option<Arc<dyn Fn(ScreenLifecycle) + Send + Sync>>,
    #[cfg(test)]
    offline_factory:Option<Arc<dyn Fn(&Settings,&str)->offline::Capture+Send+Sync>>,
}
impl SessionRuntime {
    fn production(app: tauri::AppHandle) -> Self {
        let event_app = app.clone();
        Self {
            events: Arc::new(move |name, value| {
                let _ = event_app.emit(name, value);
            }),
            native: Arc::new(MacCapture),
            timing: Timing::default(),
            app: Some(app),
            screens: None,
            #[cfg(test)]
            offline_factory:None,
        }
    }
    fn screen_event(&self, event: ScreenLifecycle) {
        if let Some(sink) = &self.screens {
            sink(event);
        } else if let Some(app) = &self.app {
            match event {
                ScreenLifecycle::Context {
                    meeting_id,
                    session_id,
                    endpoint,
                    token,
                } => {
                    screens::set_context(app, &meeting_id, &session_id, &endpoint, &token);
                }
                ScreenLifecycle::Phase(value) => screens::phase_changed(app, &value),
                ScreenLifecycle::Clear => screens::clear_context(app),
            }
        }
    }
    fn emit(&self, name: &str, value: impl Serialize) -> Result<(), ()> {
        let value = serde_json::to_value(value).map_err(|_| ())?;
        if name == "client-state" {
            self.screen_event(ScreenLifecycle::Phase(value.clone()));
            if let Some(app) = &self.app {
                tray::update(app, &value);
            }
        }
        (self.events)(name, value);
        Ok(())
    }
}
struct RetryBudget {
    failures: u32,
    unstable_sessions: u32,
    recovery_started: Option<tokio::time::Instant>,
    recovery_window: Duration,
    ready_at: Option<tokio::time::Instant>,
    healthy_interval: Duration,
}
impl RetryBudget {
    fn new(healthy_interval: Duration, recovery_window: Duration) -> Self {
        Self {
            failures: 0,
            unstable_sessions: 0,
            recovery_started: None,
            recovery_window,
            ready_at: None,
            healthy_interval,
        }
    }
    fn ready(&mut self) {
        self.ready_at = Some(tokio::time::Instant::now());
    }
    fn failed(&mut self, now: tokio::time::Instant) -> bool {
        if let Some(ready) = self.ready_at.take() {
            if now.saturating_duration_since(ready) >= self.healthy_interval {
                self.failures = 0;
                self.unstable_sessions = 0;
                self.recovery_started = None;
            } else {
                // Repeated successful handshakes followed by immediate capture
                // failure still stop after three retries. Unreachable servers
                // use a time budget instead of exhausting it in fourteen seconds.
                self.unstable_sessions += 1;
            }
        }
        self.failures = self.failures.saturating_add(1);
        self.recovery_started.get_or_insert(now);
        self.unstable_sessions <= 3 && !self.remaining(now).is_zero()
    }
    fn remaining(&self, now: tokio::time::Instant) -> Duration {
        self.recovery_started.map_or(self.recovery_window, |start|
            self.recovery_window.saturating_sub(now.saturating_duration_since(start)))
    }
    fn delay(&self, base: Duration, now: tokio::time::Instant) -> Duration {
        (base * (1 << self.failures.saturating_sub(1).min(3))).min(self.remaining(now))
    }
}

extern "C" fn native_callback(
    source: i32,
    bytes: *const u8,
    len: i32,
    level: f32,
    status: *const c_char,
) {
    if !(0..=1).contains(&source) {
        return;
    }
    let event = if !status.is_null() {
        NativeEvent::Status {
            source: source as usize,
            text: unsafe { CStr::from_ptr(status) }
                .to_string_lossy()
                .into_owned(),
        }
    } else if !bytes.is_null() && len > 0 && len <= 32000 {
        offline::offer(source as usize,unsafe { std::slice::from_raw_parts(bytes,len as usize) });
        NativeEvent::Pcm {
            source: source as usize,
            bytes: unsafe { std::slice::from_raw_parts(bytes, len as usize) }.to_vec(),
            level,
            captured: std::time::Instant::now(),
            generation: SOURCE_GENERATIONS[source as usize].load(Ordering::Acquire),
        }
    } else {
        return;
    };
    if let Some(tx) = BRIDGE
        .get_or_init(|| Mutex::new(None))
        .lock()
        .unwrap()
        .as_ref()
    {
        if tx.try_send(event).is_err() {
            OVERFLOW.store(true, Ordering::Release);
        }
    }
}
fn update(app: &SessionRuntime, state: &AppState, f: impl FnOnce(&mut Snapshot)) {
    let s = {
        let mut snapshot = state.0.snapshot.lock().unwrap();
        f(&mut snapshot);
        snapshot.clone()
    };
    let _ = app.emit("client-state", &s);
    write_snapshot_diagnostics(&s);
}
fn write_snapshot_diagnostics(s: &Snapshot) {
    if std::env::var("YEOUL_DIAGNOSTICS").as_deref() == Ok("1") {
        let path =
            std::path::Path::new(env!("CARGO_MANIFEST_DIR")).join("../../work/client-state.json");
        if let Ok(bytes) = serde_json::to_vec(&s) {
            let _ = std::fs::write(path, bytes);
        }
    }
}
fn emit_meter(app: &SessionRuntime, state: &AppState) {
    let snapshot = state.0.snapshot.lock().unwrap().clone();
    let _ = app.emit("client-meter", json!({
        "micLevel": snapshot.mic_level, "systemLevel": snapshot.system_level,
        "micChunks": snapshot.mic_chunks, "systemChunks": snapshot.system_chunks
    }));
    write_snapshot_diagnostics(&snapshot);
}
fn phase(app: &SessionRuntime, state: &AppState, p: &str, m: &str) {
    update(app, state, |s| {
        s.phase = p.into();
        s.message = m.into();
    });
}
fn gap(app: &SessionRuntime, reason: &str) {
    let _ = app.emit("client-gap", json!({"reason":reason,"interrupted":false}));
}
fn interruption(app: &SessionRuntime, reason: &str) {
    let _ = app.emit("client-gap", json!({"reason":reason,"interrupted":true}));
}
fn capture_stop() {
    unsafe { audio_stop() };
}
fn account_discard(event: NativeEvent, clocks: &mut [Clock; 2]) -> u64 {
    match event {
        NativeEvent::Pcm { source, bytes, .. } => {
            let n = (bytes.len() / 2) as u64;
            clocks[source].sample += n;
            n
        }
        NativeEvent::Status { source, text } => {
            let n = text
                .strip_prefix("audio.gap:")
                .and_then(|n| n.parse::<u64>().ok())
                .unwrap_or(0);
            clocks[source].sample += n;
            n
        }
    }
}
async fn stop_and_drain(
    audio: &mut mpsc::Receiver<NativeEvent>,
    clocks: &mut [Clock; 2],
    app: &SessionRuntime,
) -> Result<(), String> {
    app.native.stop();
    let mut lost = 0;
    let deadline = tokio::time::Instant::now() + app.timing.stop_timeout;
    loop {
        while let Ok(e) = audio.try_recv() {
            lost += account_discard(e, clocks);
        }
        if app.native.is_stopped() {
            while let Ok(e) = audio.try_recv() {
                lost += account_discard(e, clocks);
            }
            break;
        }
        if tokio::time::Instant::now() > deadline {
            interruption(app, "오디오 종료가 지연되어 미완료 자막을 중단했습니다.");
            return Err("오디오 캡처 종료가 지연되었습니다. 앱을 다시 열어 주세요.".into());
        }
        tokio::time::sleep(Duration::from_millis(20)).await;
    }
    if lost > 0 {
        gap(
            app,
            &format!(
                "캡처 중지 중 {:.2}초의 미전송 오디오가 누락되었습니다.",
                lost as f64 / 16000.
            ),
        );
    }
    Ok(())
}
async fn stop_offline_capture(audio:&mut mpsc::Receiver<NativeEvent>,app:&SessionRuntime)->Result<(),String>{
    app.native.stop();let deadline=tokio::time::Instant::now()+app.timing.stop_timeout;
    loop{while audio.try_recv().is_ok(){}if app.native.is_stopped(){while audio.try_recv().is_ok(){}return Ok(());}if tokio::time::Instant::now()>deadline{return Err("오프라인 캡처 종료가 지연되었습니다.".into());}tokio::time::sleep(Duration::from_millis(5)).await;}
}
async fn capture_start(settings: &Settings, app: &SessionRuntime) -> Result<(), String> {
    if !settings.mic_enabled && !settings.system_enabled {
        return Ok(());
    }
    let deadline = tokio::time::Instant::now() + app.timing.stop_timeout;
    while !app.native.is_stopped() {
        if tokio::time::Instant::now() > deadline {
            interruption(app, "오디오 종료 지연으로 미완료 자막을 중단했습니다.");
            return Err("이전 오디오 종료가 지연되었습니다.".into());
        }
        tokio::time::sleep(Duration::from_millis(10)).await;
    }
    if app
        .native
        .start(settings.mic_enabled, settings.system_enabled)
        == 0
    {
        Ok(())
    } else {
        interruption(app, "캡처 시작 오류로 미완료 자막을 중단했습니다.");
        Err("오디오 캡처를 시작하지 못했습니다.".into())
    }
}

#[tauri::command]
async fn start_meeting(
    app: tauri::AppHandle,
    state: tauri::State<'_, AppState>,
    preparation:Option<PreparationStart>,
    meeting_title:Option<String>,
) -> Result<(), String> {
    let mut settings = state.0.settings.lock().unwrap().clone();
    settings.meeting_title=meeting_title.unwrap_or_default().trim().to_owned();
    validate(&settings)?;
    validate_preparation_start(&preparation,&settings)?;
    if state.0.notes_busy.load(Ordering::Acquire) {
        return Err("회의록 또는 질문 작업 중입니다. 완료하거나 취소한 뒤 자막을 시작해 주세요.".into());
    }
    if state.0.busy.swap(true, Ordering::AcqRel) {
        return Err("이미 연결 중입니다.".into());
    }
    let (tx, rx) = mpsc::channel(8);
    *state.0.controls.lock().unwrap() = Some(tx);
    let owned = state.inner().clone();
    let runtime = SessionRuntime::production(app);
    update(&runtime, &owned, |s| s.ended_meeting_id = None);
    phase(
        &runtime,
        &owned,
        "connecting",
        "서버 인증을 확인하고 있습니다…",
    );
    tauri::async_runtime::spawn(async move {
        let token = tokio::task::spawn_blocking(|| {
            credential()?
                .get_password()
                .map_err(|_| "설정에서 서버 토큰을 키체인에 저장해 주세요.".to_string())
        })
        .await;
        match token {
            Ok(Ok(token)) => {
                run_connection(runtime.clone(), owned.clone(), settings, token, rx,preparation).await
            }
            Ok(Err(e)) => phase(&runtime, &owned, "error", &e),
            Err(_) => phase(&runtime, &owned, "error", "키체인에 접근하지 못했습니다."),
        }
        runtime.screen_event(ScreenLifecycle::Clear);
        runtime.native.stop();
        let deadline = tokio::time::Instant::now() + runtime.timing.stop_timeout;
        while !runtime.native.is_stopped() && tokio::time::Instant::now() < deadline {
            tokio::time::sleep(Duration::from_millis(20)).await;
        }
        if !runtime.native.is_stopped() {
            interruption(&runtime, "오디오 종료 지연으로 미완료 자막을 중단했습니다.");
        }
        *BRIDGE.get_or_init(|| Mutex::new(None)).lock().unwrap() = None;
        *owned.0.controls.lock().unwrap() = None;
        owned.0.busy.store(false, Ordering::Release);
        update(&runtime, &owned, |s| {
            s.mic_level = 0.;
            s.system_level = 0.;
            if s.mic_status.starts_with("capture.started") {
                s.mic_status = "중지됨".into();
            }
            if s.system_status.starts_with("capture.started") {
                s.system_status = "중지됨".into();
            }
        });
    });
    Ok(())
}

#[tauri::command]
fn meeting_control(
    app: tauri::AppHandle,
    state: tauri::State<AppState>,
    action: String,
    mic: Option<bool>,
    system: Option<bool>,
) -> Result<(), String> {
    let cmd = match action.as_str() {
        "pause" => Control::Pause(true),
        "resume" => Control::Pause(false),
        "stop" => Control::Stop,
        "sources" => Control::Sources(mic, system),
        _ => return Err("알 수 없는 동작입니다.".into()),
    };
    request_control(&app, &state, cmd)
}
fn request_control(app: &tauri::AppHandle, state: &AppState, cmd: Control) -> Result<(), String> {
    let stop=matches!(cmd,Control::Stop|Control::Pause(true));let sources=match &cmd{Control::Sources(m,s)=>(*m,*s),_=>(None,None)};
    request_control_with(state, cmd, || suspend_capture(app))?;offline::consent(stop,sources);Ok(())
}
fn suspend_capture(app: &tauri::AppHandle) {
    screens::suspend(app);
    capture_stop();
}
fn request_control_with(
    state: &AppState,
    cmd: Control,
    suspend: impl FnOnce(),
) -> Result<(), String> {
    let stop_capture = matches!(cmd, Control::Stop | Control::Pause(true));
    enqueue_control(state, cmd)?;
    if stop_capture {
        suspend();
    }
    Ok(())
}
// ExitRequested uses these same coordinator operations. Queue rejection must
// return before any capture or exit effect; only completed drain permits exit.
fn begin_shutdown(state: &AppState, suspend: impl FnOnce(), report: impl FnOnce(String)) -> bool {
    match request_control_with(state, Control::Stop, suspend) {
        Ok(()) => true,
        Err(error) => {
            report(error);
            false
        }
    }
}
async fn finish_shutdown(
    state: AppState,
    timeout: Duration,
    poll: Duration,
    exit: impl FnOnce(),
    report: impl FnOnce(String),
) {
    let deadline = tokio::time::Instant::now() + timeout;
    while state.0.busy.load(Ordering::Acquire) {
        if tokio::time::Instant::now() >= deadline {
            report(
                "종료가 지연되고 있습니다. 자막 창에서 상태를 확인하고 다시 종료해 주세요.".into(),
            );
            return;
        }
        tokio::time::sleep(poll).await;
    }
    exit();
}
fn enqueue_control(state: &AppState, cmd: Control) -> Result<(), String> {
    state
        .0
        .controls
        .lock()
        .unwrap()
        .as_ref()
        .ok_or("연결된 회의가 없습니다.")?
        .try_send(cmd)
        .map_err(|_| "처리 중입니다. 잠시 뒤 다시 시도해 주세요.".into())
}

async fn send<S>(sink: &mut S, value: Value) -> Result<(), ()>
where
    S: futures_util::Sink<Message> + Unpin,
{
    tokio::time::timeout(
        Duration::from_secs(2),
        sink.send(Message::Text(api_protocol::decorate(value).to_string().into())),
    )
    .await
    .map_err(|_| ())?
    .map_err(|_| ())
}

// Commands and health checks remain prioritized by the outer loop. Within the
// data path, choose fairly between a ready server event and captured audio so
// a burst of translation deltas cannot indefinitely delay PCM transmission.
async fn next_stream_or_audio<S>(
    stream: &mut S,
    audio: &mut mpsc::Receiver<NativeEvent>,
) -> futures_util::future::Either<Option<S::Item>, Option<NativeEvent>>
where
    S: futures_util::Stream + Unpin,
{
    tokio::select! {
        value = stream.next() => futures_util::future::Either::Left(value),
        value = audio.recv() => futures_util::future::Either::Right(value),
    }
}

async fn run_connection(
    app: SessionRuntime,
    state: AppState,
    mut settings: Settings,
    token: String,
    mut controls: mpsc::Receiver<Control>,
    preparation:Option<PreparationStart>,
) {
    let mut storage_ok = false;
    let mut storage_failed = false;
    // One logical meeting survives transport reconnects. A new Start creates a new id.
    let meeting_id = format!(
        "desktop-{}",
        std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .unwrap_or_default()
            .as_nanos()
    );
    let offline=offline::Capture::create(&app,&settings,&meeting_id).await;
    async {
    let mut speaker_floor=1u64;
    let mut annotation_revision=0u64;
    let mut voice_recovery=VoiceRecoveryCache::default();
    let mut resuming=false;
    let mut paused = false;
    let mut retries = RetryBudget::new(app.timing.healthy_interval, app.timing.recovery_window);
    loop {
        if retries.failures > 0 {
            phase(
                &app,
                &state,
                "reconnecting",
                &format!(
                    "연결 끊김 · 재연결 중({}회). 복구 후 새 자막 세션을 시작합니다.",
                    retries.failures
                ),
            );
            if let Some(recovery)=&offline{recovery.offline(!paused,&settings);if recovery.enabled()&&app.native.is_stopped(){if let Err(error)=capture_start(&settings,&app).await{let _=app.emit("client-control-error",error);recovery.offline(false,&settings);}}}
            let delay = tokio::time::sleep(retries.delay(app.timing.retry_base, tokio::time::Instant::now()));
            tokio::pin!(delay);
            loop {
                tokio::select! {_=&mut delay=>break,cmd=controls.recv()=>match cmd{Some(Control::Stop)|None=>{phase(&app,&state,"idle","회의를 종료했습니다.");return},Some(Control::Pause(p))=>{paused=p;app.native.stop();if let Some(recovery)=&offline{recovery.offline(!paused,&settings);if recovery.enabled(){let _=capture_start(&settings,&app).await;}}update(&app,&state,|v|v.paused=p);},Some(Control::Sources(m,s))=>{merge_sources(&mut settings,m,s);app.native.stop();if let Some(recovery)=&offline{recovery.offline(!paused,&settings);if recovery.enabled(){let _=capture_start(&settings,&app).await;}}update(&app,&state,|v|{v.mic_enabled=settings.mic_enabled;v.system_enabled=settings.system_enabled;});}}}
            }
        }
        if retries.remaining(tokio::time::Instant::now()).is_zero() { break; }
        let mut request = match settings.endpoint.clone().into_client_request() {
            Ok(v) => v,
            Err(_) => {
                phase(&app, &state, "error", "서버 주소를 확인해 주세요.");
                return;
            }
        };
        let auth = match HeaderValue::from_str(&format!("Bearer {token}")) {
            Ok(v) => v,
            Err(_) => {
                phase(&app, &state, "error", "토큰 형식을 확인해 주세요.");
                return;
            }
        };
        request.headers_mut().insert("Authorization", auth);
        let connection_future =
            tokio::time::timeout(Duration::from_secs(10).min(retries.remaining(tokio::time::Instant::now())), connect_async(request));
        tokio::pin!(connection_future);
        let connection = loop {
            tokio::select! {r=&mut connection_future=>break r,cmd=controls.recv()=>match cmd{Some(Control::Stop)|None=>{phase(&app,&state,"idle","회의를 종료했습니다.");return},Some(Control::Pause(p))=>{paused=p;app.native.stop();if let Some(recovery)=&offline{recovery.offline(!paused,&settings);if recovery.enabled(){let _=capture_start(&settings,&app).await;}}update(&app,&state,|v|v.paused=p);},Some(Control::Sources(m,s))=>{merge_sources(&mut settings,m,s);app.native.stop();if let Some(recovery)=&offline{recovery.offline(!paused,&settings);if recovery.enabled(){let _=capture_start(&settings,&app).await;}}update(&app,&state,|v|{v.mic_enabled=settings.mic_enabled;v.system_enabled=settings.system_enabled;});}}}
        };
        let (socket, _) = match connection {
            Ok(Ok(v)) => v,
            Ok(Err(tokio_tungstenite::tungstenite::Error::Http(r)))
                if r.status().as_u16() == 401 || r.status().as_u16() == 403 =>
            {
                phase(
                    &app,
                    &state,
                    "error",
                    "인증에 실패했습니다. 설정에서 서버 토큰을 확인해 주세요.",
                );
                return;
            }
            _ => {
                if !retries.failed(tokio::time::Instant::now()) {
                    break;
                }
                continue;
            }
        };
        let preserving_offline=offline.as_ref().is_some_and(offline::Capture::enabled);
        if !preserving_offline&&!app.native.is_stopped(){app.native.stop();}
        let (mut sink, mut stream) = socket.split();
        let start=api_protocol::decorate(json!({"type":"start","languages":settings.languages,"auto_language":true,"translation_language":settings.translation_language,"fallback_language":settings.fallback_language,"transcription_only":settings.transcription_only,"sources":{"mic":settings.mic_language,"system":settings.system_language},"save_transcript":settings.save_transcript,"save_audio":settings.save_transcript && settings.save_audio,"auto_notes":settings.save_transcript && settings.auto_notes,"auto_notes_language":settings.auto_notes_language,"meeting_title":settings.meeting_title,"context_enabled":settings.context_enabled,"meeting_topic":settings.meeting_topic,"reference_documents":settings.reference_documents,"personal_context":summary_profile(&settings),"meeting_id":meeting_id,"next_speaker_number":speaker_floor,"resuming":resuming,"voice_recovery":2,"speaker_turns":1,"whole_caption_translation":1,"voice_checkpoint":if resuming{voice_recovery.token()}else{None},"annotation_revision":annotation_revision,"preparation":preparation}));
        let start_request_id=start["request_id"].as_str().unwrap_or("").to_owned();
        if send(&mut sink,start).await.is_err(){if !retries.failed(tokio::time::Instant::now()){break}continue}
        phase(
            &app,
            &state,
            "loading",
            if settings.transcription_only || settings.languages.len() <= 1 {
                "음성 인식 모델을 준비하고 있습니다…"
            } else {
                "음성 인식·번역 모델을 준비하고 있습니다…"
            },
        );
        let stop_deadline = tokio::time::Instant::now() + app.timing.stop_timeout;
        while !preserving_offline&&!app.native.is_stopped() {
            if tokio::time::Instant::now() > stop_deadline {
                interruption(
                    &app,
                    "이전 오디오 종료 지연으로 미완료 자막을 중단했습니다.",
                );
                phase(
                    &app,
                    &state,
                    "error",
                    "이전 오디오 캡처 종료가 지연되었습니다. 앱을 다시 열어 주세요.",
                );
                return;
            }
            tokio::time::sleep(Duration::from_millis(10)).await;
        }
        for generation in &SOURCE_GENERATIONS {
            generation.fetch_add(1, Ordering::AcqRel);
        }
        let (tx, mut audio) = mpsc::channel(AUDIO_CAPACITY);
        *BRIDGE.get_or_init(|| Mutex::new(None)).lock().unwrap() = Some(tx);
        OVERFLOW.store(false, Ordering::Release);
        let mut clocks = [Clock::default(), Clock::default()];
        let mut ready = false;
        let mut capture_origin = std::time::Instant::now();
        let mut align_next = [true, true];
        let mut initial_alignment: [Option<u64>; 2] = [None, None];
        let mut finishing: Option<tokio::time::Instant> = None;
        let mut tick = tokio::time::interval(app.timing.tick);
        let mut meter_dirty = false;
        let mut last_meter = tokio::time::Instant::now() - Duration::from_millis(100);
        let mut last_event = tokio::time::Instant::now();
        let mut last_ping = tokio::time::Instant::now();
        update(&app, &state, |v| {
            v.session_id = None;
            v.paused = paused;
            v.mic_enabled = settings.mic_enabled;
            v.system_enabled = settings.system_enabled;
            v.mic_status = "대기".into();
            v.system_status = "대기".into();
            v.mic_chunks = 0;
            v.system_chunks = 0;
        });
        'connected: loop {
            if OVERFLOW.swap(false, Ordering::AcqRel) {
                gap(
                    &app,
                    "전송 대기열이 가득 차 캡처를 중지했습니다. 새 세션으로 재연결합니다.",
                );
                break;
            }
            tokio::select! {biased;
                cmd=controls.recv()=>match cmd{
                    Some(Control::Stop)|None=>{
                        voice_recovery.clear();
                        if let Some(recovery)=&offline{recovery.offline(false,&settings);}
                        if let Err(e)=stop_and_drain(&mut audio,&mut clocks,&app).await{phase(&app,&state,"error",&e);return}
                        if send(&mut sink,json!({"type":"stop"})).await.is_err(){interruption(&app,"종료 중 연결이 끊겨 자막이 완료되지 않았습니다.");phase(&app,&state,"idle","회의를 종료했습니다. 일부 자막은 완료되지 않았습니다.");return}
                        finishing=Some(tokio::time::Instant::now());phase(&app,&state,"finishing","남은 자막을 마무리하고 있습니다…");
                    },
                    Some(Control::Pause(p))if finishing.is_none()=>{
                        paused=p;if let Some(recovery)=&offline{recovery.offline(false,&settings);}
                        if let Err(e)=stop_and_drain(&mut audio,&mut clocks,&app).await{phase(&app,&state,"error",&e);return}
                        if ready{if send(&mut sink,json!({"type":if p{"pause"}else{"resume"}})).await.is_err(){break}if !p{align_next=[true,true];if let Err(e)=capture_start(&settings,&app).await{phase(&app,&state,"error",&e);return}}}
                        if !ready{if let Some(recovery)=&offline{recovery.offline(!paused,&settings);if recovery.enabled(){if let Err(e)=capture_start(&settings,&app).await{phase(&app,&state,"error",&e);return;}}}}
                        update(&app,&state,|v|{v.paused=p;v.phase=if p{"paused"}else if ready{"live"}else{"loading"}.into();v.message=if p{"일시 정지 · 오디오를 전송하지 않습니다."}else{"실시간 자막"}.into();v.mic_level=0.;v.system_level=0.;if p{v.mic_status="일시 정지".into();v.system_status="일시 정지".into();}});
                    },
                    Some(Control::Sources(m,s))if finishing.is_none()=>{
                        let previous=[settings.mic_enabled,settings.system_enabled];merge_sources(&mut settings,m,s);let current=[settings.mic_enabled,settings.system_enabled];
                        if !ready{if let Some(recovery)=&offline{recovery.offline(!paused,&settings);}}
                        let capturing=ready||offline.as_ref().is_some_and(offline::Capture::enabled);
                        for source in 0..2{if current[source]!=previous[source]{SOURCE_GENERATIONS[source].fetch_add(1,Ordering::AcqRel);align_next[source]=true;if capturing&&!paused&&!app.native.is_stopped(){app.native.set_source(source,current[source]);}if ready&&!current[source]&&send(&mut sink,json!({"type":"flush","source":if source==0{"mic"}else{"system"}})).await.is_err(){break 'connected;}}}
                        if capturing&&!paused&&app.native.is_stopped(){if let Err(e)=capture_start(&settings,&app).await{phase(&app,&state,"error",&e);return}}
                        update(&app,&state,|v|{v.mic_enabled=current[0];v.system_enabled=current[1];for source in 0..2{if current[source]!=previous[source]{let status=if current[source]{"대기"}else{"꺼짐"}.into();if source==0{v.mic_status=status;v.mic_level=0.}else{v.system_status=status;v.system_level=0.}}}if !current[0]&&!current[1]{v.message="모든 입력이 꺼져 있습니다. 입력을 켜 주세요.".into();}else if !paused{v.message="실시간 자막 · 음성이 들어오면 표시됩니다.".into();}});
                    },_=>{}
                },
                _=tick.tick()=>{
                    if meter_dirty && ready && !paused && finishing.is_none() && last_meter.elapsed()>=Duration::from_millis(100) {
                        emit_meter(&app,&state);meter_dirty=false;last_meter=tokio::time::Instant::now();
                    }
                    if finishing.is_some_and(|t|t.elapsed()>Duration::from_secs(31)){interruption(&app,"종료 제한 시간을 넘겨 미완료 자막을 중단했습니다.");phase(&app,&state,"idle","회의가 종료되었습니다. 일부 자막은 완료되지 않았습니다.");return}
                    if !ready&&last_event.elapsed()>Duration::from_secs(120)||ready&&last_event.elapsed()>Duration::from_secs(45){break}
                    if ready&&last_ping.elapsed()>Duration::from_secs(20){if send(&mut sink,json!({"type":"ping"})).await.is_err(){break}last_ping=tokio::time::Instant::now();}
                },
                io=next_stream_or_audio(&mut stream,&mut audio)=>match io{
                  futures_util::future::Either::Left(event)=>match event{
                    Some(Ok(Message::Text(text)))=>{
                        last_event=tokio::time::Instant::now();let Ok(mut event)=serde_json::from_str::<Value>(&text)else{continue};let kind=event["type"].as_str().unwrap_or("").to_owned();
                        if event.get("api_version").is_some()&&event["api_version"].as_u64()!=Some(api_protocol::version()){app.native.stop();phase(&app,&state,"error","앱과 서버의 API 버전이 다릅니다. 업데이트해 주세요.");return}
                        if kind=="session.ready" {if let Err(error)=api_protocol::verify(&event,&start_request_id){app.native.stop();phase(&app,&state,"error",&error.error);return}}

                        if kind=="voice.checkpoint" {
                            if ready&&finishing.is_none()&&voice_recovery.observe(&event,&meeting_id){let _=app.emit("server-event",json!({"type":"speaker.recovery_unavailable","session_id":event["session_id"],"event_seq":event["event_seq"]}));}
                            if ready&&finishing.is_none(){if let Some(identity)=voice_recovery.acknowledgement(&event,&meeting_id){if send(&mut sink,json!({"type":"voice.checkpoint_ack","checkpoint_id":identity})).await.is_err(){break 'connected;}}}
                            continue;
                        }
                        speaker_floor=next_speaker_floor(speaker_floor,&event);
                        if let Some(revision)=event["annotations"]["revision"].as_u64().filter(|n|*n<=9_007_199_254_740_991){annotation_revision=annotation_revision.max(revision);}
                        if kind=="speaker.reset"{voice_recovery.clear();}
                        if kind=="audio.gap"{let source=match event["source"].as_str(){Some("mic")=>Some(0),Some("system")=>Some(1),_=>None};if let Some(source)=source{if event["start_sample"]==0&&initial_alignment[source].is_some()&&initial_alignment[source]==event["end_sample"].as_u64(){event["initial_alignment"]=json!(true);}initial_alignment[source]=None;}}

                        if kind=="storage.error" { storage_failed = true; }
                        if kind=="session.ready"&&!ready{
                            if !automatic_language_acknowledged(&event) {
                                phase(&app,&state,"error","서버가 선택 언어 자동 감지를 지원하지 않습니다. 집 서버를 업데이트한 뒤 다시 시작해 주세요.");
                                return;
                            }
                            if !settings.meeting_title.is_empty() && event["meeting_title_applied"]!=true {
                                let _=app.emit("client-control-error","서버가 회의 제목 문맥 적용을 확인하지 않았습니다. 집 서버를 업데이트해 주세요.");
                            }
                            if !profile_acknowledged(&settings,&event) {let _=app.emit("client-control-error","서버가 내 정보 적용을 확인하지 않았습니다. 자막은 계속 표시됩니다. 서버를 업데이트해 주세요.");}
                            voice_recovery.begin(&event);
                            resuming=true;
                            storage_ok = settings.save_transcript && saving_acknowledged(&settings,&meeting_id,&event);
                            if !saving_acknowledged(&settings, &meeting_id, &event) {
                                let _=app.emit("server-event",json!({"type":"storage.error","error":"서버가 전사 저장을 확인하지 않았습니다. 서버 업데이트와 저장 상태를 확인해 주세요."}));
                            }
                            if settings.save_transcript && saving_acknowledged(&settings,&meeting_id,&event) {
                                if let Some(session_id)=event["session_id"].as_str() {app.screen_event(ScreenLifecycle::Context {meeting_id:meeting_id.clone(),session_id:session_id.into(),endpoint:settings.endpoint.clone(),token:token.clone()});}
                            }
                            if let Some(recovery)=&offline{if !app.native.is_stopped(){if let Err(e)=stop_offline_capture(&mut audio,&app).await{phase(&app,&state,"error",&e);return;}}recovery.offline(false,&settings);clocks=[Clock::default(),Clock::default()];for generation in &SOURCE_GENERATIONS{generation.fetch_add(1,Ordering::AcqRel);}}
                            if storage_ok{if let Some(recovery)=&offline{recovery.confirm(event["transcript_revision"].as_u64().unwrap_or(0));}}
                            ready=true;retries.ready();capture_origin=std::time::Instant::now();update(&app,&state,|v|v.session_id=event["session_id"].as_str().map(str::to_owned));let _=app.emit("server-event",&event);
                            if settings.save_transcript && settings.save_audio && event["audio_recording"]!=true {
                                let _=app.emit("server-event",json!({"type":"recording.error","error":"서버가 원본 음성 저장을 확인하지 않았습니다. 음성 저장은 중단됐으며 자막은 계속 표시됩니다. 서버를 업데이트해 주세요."}));
                            }
                            if finishing.is_none(){if paused{if send(&mut sink,json!({"type":"pause"})).await.is_err(){break}phase(&app,&state,"paused","일시 정지 · 오디오를 전송하지 않습니다.");}else{if let Err(e)=capture_start(&settings,&app).await{phase(&app,&state,"error",&e);return}phase(&app,&state,"live","실시간 자막 · 음성이 들어오면 표시됩니다.");}}
                        }else{let _=app.emit("server-event",&event);}
                        if kind=="server.busy" {
                            phase(&app,&state,"error","서버에서 회의록 또는 질문 작업 중입니다. 완료하거나 취소한 뒤 자막을 시작해 주세요.");
                            return;
                        }
                        if kind=="session.finished"{if storage_ok && !storage_failed { update(&app,&state,|v| v.ended_meeting_id=Some(meeting_id.clone())); } if let Err(e)=stop_and_drain(&mut audio,&mut clocks,&app).await{phase(&app,&state,"error",&e);return}phase(&app,&state,"idle","회의를 종료했습니다. 자막은 이 창에서 계속 읽을 수 있습니다.");return}
                        if kind=="preparation.error"{phase(&app,&state,"error",event["error"].as_str().unwrap_or("선택한 회의 준비를 다시 확인해 주세요."));return}
                        if kind=="protocol.error"||kind=="model.error"{update(&app,&state,|v|v.message=if kind=="model.error"{"모델 오류가 발생했습니다. 서버 상태를 확인해 주세요."}else{"서버가 요청을 거절했습니다. 입력 설정을 확인해 주세요."}.into());}
                    },
                    Some(Ok(Message::Ping(p)))=>{last_event=tokio::time::Instant::now();if !matches!(tokio::time::timeout(Duration::from_secs(2),sink.send(Message::Pong(p))).await,Ok(Ok(()))){break}},
                    Some(Ok(Message::Pong(_)))=>last_event=tokio::time::Instant::now(),Some(Ok(Message::Close(_)))|Some(Err(_))|None=>break,_=>{}
                },
                  futures_util::future::Either::Right(event)=>match event{
                    Some(NativeEvent::Pcm{source,bytes,level,captured,generation})=>{
                        if !ready{continue;}
                        if paused||finishing.is_some()||source==0&&!settings.mic_enabled||source==1&&!settings.system_enabled||generation!=SOURCE_GENERATIONS[source].load(Ordering::Acquire){account_discard(NativeEvent::Pcm{source,bytes,level,captured,generation},&mut clocks);gap(&app,"중지된 입력의 미전송 오디오를 누락 구간으로 처리했습니다.");continue}
                        if align_next[source]{let initial=clocks[source].seq==0&&clocks[source].sample==0;clocks[source].align_restart(captured,capture_origin,bytes.len()/2);if initial&&clocks[source].sample>0{initial_alignment[source]=Some(clocks[source].sample);}align_next[source]=false;}
                        {let mut v=state.0.snapshot.lock().unwrap();if source==0{v.mic_level=level}else{v.system_level=level}}
                        meter_dirty=true;
                        let initial=clocks[source].seq==0 && initial_alignment[source]==Some(clocks[source].sample);
                        let mut packet=clocks[source].packet(source,&bytes);
                        if initial {packet["initial_alignment"]=json!(true);}
                        if send(&mut sink,packet).await.is_err(){break}
                        #[cfg(test)]
                        let _=app.emit("test-audio-sent",json!({"source":source,"age_ms":captured.elapsed().as_secs_f64()*1000.}));
                        {let mut v=state.0.snapshot.lock().unwrap();if source==0{v.mic_chunks+=1}else{v.system_chunks+=1}}
                    },
                    Some(NativeEvent::Status{source,text})=>{
                        if status_restarts_source(&text){align_next[source]=true;}
                        if (status_restarts_source(&text)||terminal_source_error(&text))&&ready&&send(&mut sink,json!({"type":"flush","source":if source==0{"mic"}else{"system"}})).await.is_err(){break}
                        if let Some(samples)=text.strip_prefix("audio.gap:").and_then(|v|v.parse::<u64>().ok()){clocks[source].sample+=samples;gap(&app,"오디오 처리 지연으로 입력 일부가 누락되었습니다.");}
                        update(&app,&state,|v|{if source==0{v.mic_status=text}else{v.system_status=text}});
                    },None=>{}
                  },
                }
            }
        }
        if let Err(e) = stop_and_drain(&mut audio, &mut clocks, &app).await {
            phase(&app, &state, "error", &e);
            return;
        }
        *BRIDGE.get_or_init(|| Mutex::new(None)).lock().unwrap() = None;
        interruption(
            &app,
            if offline.is_some(){"연결이 끊겼습니다. 허용된 입력의 음성을 로컬 복구로 보관하며, 회의 후 별도로 복구할 수 있습니다."}else{"연결이 끊겼습니다. 이 구간의 오디오는 복구되지 않으며, 미완료 자막은 중단됩니다."},
        );
        if finishing.is_some() {
            phase(
                &app,
                &state,
                "idle",
                "회의를 종료했습니다. 연결이 끊겨 일부 자막이 중단되었습니다.",
            );
            return;
        }
        if !retries.failed(tokio::time::Instant::now()) {
            break;
        }
    }
    phase(
        &app,
        &state,
        "error",
        "자동 재연결을 중단했습니다. 서버와 네트워크를 확인한 뒤 다시 시작해 주세요.",
    );
    }.await;
    if let Some(recovery)=&offline{if !app.native.is_stopped(){app.native.stop();}recovery.finish().await;}
}

pub fn run() {
    tauri::Builder::default()
        .plugin(tauri_plugin_dialog::init())
        .plugin(tauri_plugin_global_shortcut::Builder::new().with_handler(shortcuts::handle).build())
        .setup(|app| {
            let settings = app
                .path()
                .app_config_dir()
                .ok()
                .and_then(|p| std::fs::read(p.join("settings.json")).ok())
                .and_then(|b| serde_json::from_slice::<Settings>(&b).ok())
                .filter(|s| validate(s).is_ok())
                .unwrap_or_default();
            app.manage(AppState(Arc::new(Inner {
                settings: Mutex::new(settings),
                snapshot: Mutex::new(Snapshot::default()),
                busy: AtomicBool::new(false),
                notes_busy: AtomicBool::new(false),
                notes_cancel: Mutex::new(None),
                compose_cancel: Mutex::new(None),
                live_question_cancel: Mutex::new(None),
                controls: Mutex::new(None),
            })));
            screens::setup(app.handle());
            shortcuts::setup(app.handle());
            offline::setup(app.handle());
            let placement = placement::load(app.handle());
            app.manage(placement::PlacementState(Mutex::new(placement.clone())));
            if let Some(window) = app.get_webview_window("main") {
                // Position while hidden; React reveals only after its first chooser is committed.
                if let Err(error) = placement::restore(&window, &placement) {
                    eprintln!("{error}");
                }
            }
            if let Some(window)=app.get_webview_window("main"){placement::install(&window);}
            tray::setup(app.handle())?;
            suggestions::setup(app.handle());
            calendar::setup(app.handle());
            Ok(())
        })
        .invoke_handler(tauri::generate_handler![
            offline::offline_recovery_list,
            offline::offline_recovery_action,
            offline::offline_recovery_discard_all,
            calendar::calendar_show,
            calendar::calendar_state,
            calendar::calendar_refresh,
            calendar::calendar_configure,
            calendar::calendar_event,
            calendar::calendar_open,
            calendar::calendar_dismiss,
            suggestions::meeting_suggestion_state,
            suggestions::meeting_suggestion_configure,
            suggestions::meeting_suggestion_action,
            suggestions::meeting_suggestion_preview,
            settings::load_settings,
            permissions::capture_permissions,
            permissions::open_privacy_settings,
            settings::save_settings,
            settings::import_local_token,
            library::test_server_connection,
            start_meeting,
            meeting_control,
            library::library_request,
            library::copy_notes,
            exports::save_meeting_export,
            recordings::save_recording,
            backups::archive_backup,
            documents::import_reference_document,
            documents::cancel_document_import,
            library::cancel_notes,
            library::compose_translation,
            library::cancel_composer,
            library::ask_live,
            library::cancel_live_question,
            shortcuts::shortcut_settings,
            shortcuts::configure_shortcuts,
            placement::load_window_placement,
            placement::set_window_placement,
            placement::show_main_window,
            tray::hide_main_window,
            tray::quit_app,
            screens::screen_capture_preview,
            screens::screen_capture_meeting_off,
            screens::screen_capture_state,
            screens::screen_capture_configure,
            screens::screen_capture_pick_window,
            screens::screen_capture_permissions
        ])
        .on_window_event(|window, event| {
            if window.label()=="main"&&matches!(event,tauri::WindowEvent::Focused(true)){if let Some(card)=window.get_webview_window("calendar-reminder"){let _=card.hide();}}

            if let tauri::WindowEvent::CloseRequested { api, .. } = event {
                api.prevent_close();
                if window.label()=="meeting-suggestion"{suggestions::close_card(window.app_handle());return;}
                if let Some(webview) = window.get_webview_window(window.label()) {
                    if let Err(error) = tray::hide_main_window(webview) {
                        tray::quit_error(window.app_handle(), error);
                    }
                }
            }
        })
        .build(tauri::generate_context!())
        .expect("Unable to build captions application")
        .run(|app, event| {
            #[cfg(target_os = "macos")]
            if matches!(&event, tauri::RunEvent::Reopen { .. }) {
                if let Err(error) = tray::show(app) {
                    tray::quit_error(app, error);
                }
            }
            if let tauri::RunEvent::ExitRequested { api, .. } = event {
                let state = app.state::<AppState>();
                if state.0.busy.load(Ordering::Acquire) {
                    api.prevent_exit();
                    if !begin_shutdown(
                        &state,
                        || suspend_capture(app),
                        |error| tray::quit_error(app, error),
                    ) {
                        return;
                    }
                    let handle = app.clone();
                    let state = state.inner().clone();
                    tauri::async_runtime::spawn(async move {
                        finish_shutdown(
                            state,
                            Duration::from_secs(38),
                            Duration::from_millis(100),
                            || handle.exit(0),
                            |error| tray::quit_error(&handle, error),
                        )
                        .await;
                    });
                } else {
                    screens::suspend(app);
                    capture_stop();
                }
            }
        });
}
#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn older_preferences_migrate_with_optional_features_disabled() {
        let mut value = serde_json::to_value(Settings::default()).unwrap();
        value.as_object_mut().unwrap().remove("autoNotes");
        value.as_object_mut().unwrap().remove("autoNotesLanguage");
        for key in ["contextEnabled","meetingTopic","referenceDocuments","personalContext"] {value.as_object_mut().unwrap().remove(key);}
        let old: Settings = serde_json::from_value(value).unwrap();
        assert!(!old.auto_notes);
        assert!(!old.context_enabled);
        assert!(!old.personal_context.enabled);
        assert!(old.meeting_topic.is_empty()&&old.reference_documents.is_empty());
        assert_eq!(old.auto_notes_language,"ko");
        assert!(validate(&old).is_ok());
        let bad = Settings {auto_notes_language:"bn".into(),..old};
        assert!(validate(&bad).is_err());
    }
    #[test]
    fn personal_context_bounds_and_default_off() {
        let mut settings=Settings::default();
        assert!(!settings.personal_context.enabled);
        settings.personal_context=PersonalContext {enabled:true,name:"Alex".into(),role:"한".repeat(120),company:"Orchid".into(),focus:"한".repeat(300)};
        assert!(validate(&settings).is_ok());
        assert_eq!(summary_profile(&settings)["name"],"Alex");
        assert!(!profile_acknowledged(&settings,&json!({"type":"session.ready"})));
        assert!(profile_acknowledged(&settings,&json!({"personal_context":{"version":1,"enabled":true}})));
        assert!(!profile_acknowledged(&settings,&json!({"personal_context":{"version":1,"enabled":"true"}})));
        settings.save_transcript=false;assert!(summary_profile(&settings).is_null());
        settings.save_transcript=true;settings.personal_context.enabled=false;assert!(summary_profile(&settings).is_null());
        settings.personal_context.name="a".repeat(81);assert!(validate(&settings).is_err());
        settings.personal_context.name="Alex\nInjected".into();assert!(validate(&settings).is_err());
    }
    #[test]
    fn meeting_context_bounds_count_unicode_characters_and_validate_document_bodies() {
        let mut value=Settings {context_enabled:true,meeting_topic:"한".repeat(500),reference_documents:vec![ReferenceDocument {title:"자료".into(),text:"ভা".repeat(500)}],..Settings::default()};
        assert!(validate(&value).is_ok());
        value.reference_documents.push(ReferenceDocument {title:"추가".into(),text:"a".repeat(1001)});
        assert!(validate(&value).is_err());value.reference_documents.clear();value.meeting_topic="a".repeat(501);assert!(validate(&value).is_err());
    }
    fn queued_state(sender: mpsc::Sender<Control>) -> AppState {
        AppState(Arc::new(Inner {
            settings: Mutex::new(Settings::default()),
            snapshot: Mutex::new(Snapshot::default()),
            busy: AtomicBool::new(true),
            notes_busy: AtomicBool::new(false),
            notes_cancel: Mutex::new(None),
                compose_cancel: Mutex::new(None),
                live_question_cancel: Mutex::new(None),
            controls: Mutex::new(Some(sender)),
        }))
    }
    #[test]
    fn accepted_stop_and_pause_immediately_suspend_capture_through_shared_control_operation() {
        for command in [Control::Stop, Control::Pause(true)] {
            let (tx, mut rx) = mpsc::channel(1);
            let state = queued_state(tx);
            let suspended = AtomicBool::new(false);
            request_control_with(&state, command, || suspended.store(true, Ordering::Release))
                .unwrap();
            assert!(suspended.load(Ordering::Acquire));
            assert!(rx.try_recv().is_ok());
        }
    }
    #[tokio::test]
    async fn shutdown_coordinator_exits_only_after_drain_completion() {
        let (tx, mut rx) = mpsc::channel(1);
        let state = queued_state(tx);
        let effects = Arc::new(Mutex::new(Vec::new()));
        assert!(begin_shutdown(
            &state,
            || effects.lock().unwrap().push("suspend"),
            |_| effects.lock().unwrap().push("error")
        ));
        assert_eq!(*effects.lock().unwrap(), vec!["suspend"]);
        assert!(matches!(rx.try_recv(), Ok(Control::Stop)));
        let drained = state.clone();
        let complete = tokio::spawn(async move {
            tokio::time::sleep(Duration::from_millis(2)).await;
            drained.0.busy.store(false, Ordering::Release);
        });
        finish_shutdown(
            state,
            Duration::from_millis(50),
            Duration::from_millis(1),
            || effects.lock().unwrap().push("exit"),
            |_| effects.lock().unwrap().push("error"),
        )
        .await;
        complete.await.unwrap();
        assert_eq!(*effects.lock().unwrap(), vec!["suspend", "exit"]);
    }
    #[tokio::test]
    async fn shutdown_coordinator_timeout_reports_error_and_stays_alive() {
        let (tx, _rx) = mpsc::channel(1);
        let state = queued_state(tx);
        let effects = Mutex::new(Vec::new());
        assert!(begin_shutdown(
            &state,
            || effects.lock().unwrap().push("suspend"),
            |_| effects.lock().unwrap().push("error")
        ));
        finish_shutdown(
            state.clone(),
            Duration::from_millis(3),
            Duration::from_millis(1),
            || effects.lock().unwrap().push("exit"),
            |error| {
                assert!(error.contains("종료가 지연"));
                effects.lock().unwrap().push("error");
            },
        )
        .await;
        assert_eq!(*effects.lock().unwrap(), vec!["suspend", "error"]);
        assert!(state.0.busy.load(Ordering::Acquire));
    }
    #[test]
    fn shutdown_coordinator_rejects_full_and_closed_queues_without_stopping_or_exiting() {
        for closed in [false, true] {
            let (tx, rx) = mpsc::channel(1);
            if !closed {
                tx.try_send(Control::Pause(false)).unwrap();
            }
            let state = queued_state(tx);
            let receiver = if closed {
                drop(rx);
                None
            } else {
                Some(rx)
            };
            let effects = Mutex::new(Vec::new());
            assert!(!begin_shutdown(
                &state,
                || effects.lock().unwrap().push("suspend"),
                |_| effects.lock().unwrap().push("error")
            ));
            assert_eq!(*effects.lock().unwrap(), vec!["error"]);
            assert!(state.0.busy.load(Ordering::Acquire));
            drop(receiver);
        }
    }
    #[test]
    fn command_queue_failure_is_explicit_and_does_not_change_session_state() {
        let (tx, mut rx) = mpsc::channel(1);
        let state = AppState(Arc::new(Inner {
            settings: Mutex::new(Settings::default()),
            snapshot: Mutex::new(Snapshot::default()),
            busy: AtomicBool::new(true),
            notes_busy: AtomicBool::new(false),
            notes_cancel: Mutex::new(None),
                compose_cancel: Mutex::new(None),
                live_question_cancel: Mutex::new(None),
            controls: Mutex::new(Some(tx)),
        }));
        assert!(enqueue_control(&state, Control::Pause(true)).is_ok());
        assert!(enqueue_control(&state, Control::Stop).is_err());
        assert!(!state.0.snapshot.lock().unwrap().paused);
        assert!(matches!(rx.try_recv(), Ok(Control::Pause(true))));
        drop(rx);
        assert!(enqueue_control(&state, Control::Stop).is_err());
    }
    #[test]
    fn saving_requires_matching_explicit_server_acknowledgement() {
        let mut settings = Settings::default();
        assert!(!saving_acknowledged(
            &settings,
            "meeting",
            &json!({"type":"session.ready"})
        ));
        assert!(!saving_acknowledged(
            &settings,
            "meeting",
            &json!({"meeting_id":"wrong"})
        ));
        assert!(saving_acknowledged(
            &settings,
            "meeting",
            &json!({"meeting_id":"meeting"})
        ));
        settings.save_transcript = false;
        assert!(saving_acknowledged(
            &settings,
            "meeting",
            &json!({"type":"session.ready"})
        ));
    }
    #[test]
    fn legacy_settings_migrate_to_visible_recording_preference() {
        let mut value = serde_json::to_value(Settings::default()).unwrap();
        value.as_object_mut().unwrap().remove("saveTranscript");
        value.as_object_mut().unwrap().remove("saveAudio");
        let migrated: Settings = serde_json::from_value(value).unwrap();
        assert!(migrated.save_transcript);
        assert!(!migrated.save_audio);
    }
    #[test]
    fn one_meeting_title_is_bounded_and_never_saved_in_settings() {
        let mut s=Settings::default();s.meeting_title="Vertica integration".into();assert!(validate(&s).is_ok());
        let value=serde_json::to_value(&s).unwrap();assert!(value.get("meetingTitle").is_none());
        assert!(serde_json::from_value::<Settings>(value).unwrap().meeting_title.is_empty());
        s.meeting_title="한".repeat(201);assert!(validate(&s).is_err());s.meeting_title="bad\nline".into();assert!(validate(&s).is_err());
    }
    #[test]
    fn settings_guard_languages_and_transport() {
        let mut s = Settings::default();
        assert!(validate(&s).is_ok());
        s.languages[1] = "ko".into();
        assert!(validate(&s).is_err());
        s = Settings::default();
        s.endpoint = "ws://example.com/ws".into();
        assert!(validate(&s).is_err());
        s.endpoint = "wss://example.com/ws?token=secret".into();
        assert!(validate(&s).is_err());
        s.endpoint = "wss://example.com/ws".into();
        assert!(validate(&s).is_ok());
        for allowed in [
            "ws://100.64.0.1:8765/ws",
            "ws://100.127.255.254:8765/ws",
            "ws://[fd7a:115c:a1e0::1]:8765/ws",
            "wss://my-mac.tail1234.ts.net/ws",
        ] {
            s.endpoint = allowed.into();
            assert!(validate(&s).is_ok(), "expected allowed endpoint: {allowed}");
        }
        for rejected in [
            "ws://100.63.255.255:8765/ws",
            "ws://100.128.0.1:8765/ws",
            "ws://192.168.1.10:8765/ws",
            "ws://[fd7a:115c:a1e1::1]:8765/ws",
            "ws://my-mac.tail1234.ts.net/ws",
        ] {
            s.endpoint = rejected.into();
            assert!(validate(&s).is_err(), "expected rejected endpoint: {rejected}");
        }
    }
    #[test]
    fn settings_support_one_to_six_languages_and_translation_destinations() {
        for count in 1..=LANGUAGES.len() {
            let mut settings=Settings::default();
            settings.languages=LANGUAGES[..count].iter().map(|x|x.to_string()).collect();
            settings.mic_language=settings.languages[0].clone();
            settings.system_language=settings.languages[0].clone();
            settings.translation_language=Some(settings.languages[0].clone());
            settings.fallback_language=if count>1 {Some(settings.languages[1].clone())}else{None};
            assert!(validate(&settings).is_ok());
            if count>1 {settings.fallback_language=settings.translation_language.clone();assert!(validate(&settings).is_err());}
        }
        let mut empty=Settings::default();empty.languages.clear();assert!(validate(&empty).is_err());
        let mut old=serde_json::to_value(Settings::default()).unwrap();
        assert!(old.get("transcriptionOnly").is_none());
        old.as_object_mut().unwrap().remove("translationLanguage");old.as_object_mut().unwrap().remove("fallbackLanguage");
        let migrated:Settings=serde_json::from_value(old).unwrap();assert!(validate(&migrated).is_ok());
        assert!(!migrated.transcription_only);
        let mut transcribe_only=Settings::default();
        transcribe_only.transcription_only=true;
        let encoded=serde_json::to_value(&transcribe_only).unwrap();
        assert_eq!(encoded["transcriptionOnly"],json!(true));
        let decoded:Settings=serde_json::from_value(encoded).unwrap();
        assert!(decoded.transcription_only && validate(&decoded).is_ok());
    }
    #[test]
    fn legacy_language_hint_servers_cannot_silently_disable_auto_detection() {
        assert!(!automatic_language_acknowledged(&json!({"type":"session.ready"})));
        assert!(!automatic_language_acknowledged(&json!({"language_detection":"explicit_hints"})));
        assert!(automatic_language_acknowledged(&json!({"language_detection":"selected_languages"})));
    }
    #[test]
    fn independent_clocks_and_explicit_sample_gap() {
        let mut c = [Clock::default(), Clock::default()];
        assert_eq!(c[0].packet(0, &[0; 3200])["sample_start"], 0);
        c[0].sample += 160;
        assert_eq!(c[0].packet(0, &[0; 3200])["sample_start"], 1760);
        assert_eq!(c[1].packet(1, &[0; 3200])["seq"], 0);
        assert_eq!(c[0].seq, 2);
    }
    #[test]
    fn bounded_queue_reports_congestion() {
        let (tx, mut rx) = mpsc::channel(2);
        for _ in 0..2 {
            assert!(tx
                .try_send(NativeEvent::Status {
                    source: 0,
                    text: "ok".into()
                })
                .is_ok())
        }
        assert!(tx
            .try_send(NativeEvent::Status {
                source: 0,
                text: "lost".into()
            })
            .is_err());
        while rx.try_recv().is_ok() {}
        assert!(rx.try_recv().is_err());
    }
    #[test]
    fn pause_discards_backlog_but_preserves_independent_sample_clocks() {
        let mut clocks = [Clock::default(), Clock::default()];
        let (tx, mut rx) = mpsc::channel(8);
        tx.try_send(NativeEvent::Pcm {
            source: 0,
            bytes: vec![0; 3200],
            level: 0.,
            captured: std::time::Instant::now(),
            generation: 0,
        })
        .unwrap();
        tx.try_send(NativeEvent::Status {
            source: 0,
            text: "audio.gap:80".into(),
        })
        .unwrap();
        tx.try_send(NativeEvent::Pcm {
            source: 1,
            bytes: vec![0; 3200],
            level: 0.,
            captured: std::time::Instant::now(),
            generation: 0,
        })
        .unwrap();
        let mut lost = 0;
        while let Ok(event) = rx.try_recv() {
            lost += account_discard(event, &mut clocks);
        }
        assert_eq!(lost, 3280);
        assert!(rx.try_recv().is_err());
        let resumed = clocks[0].packet(0, &[0; 3200]);
        assert_eq!(resumed["sample_start"], 1680);
        assert_eq!(resumed["seq"], 0);
        assert_eq!(clocks[1].sample, 1600);
    }
    struct BlockedSink;
    impl futures_util::Sink<Message> for BlockedSink {
        type Error = ();
        fn poll_ready(
            self: std::pin::Pin<&mut Self>,
            _: &mut std::task::Context<'_>,
        ) -> std::task::Poll<Result<(), ()>> {
            std::task::Poll::Pending
        }
        fn start_send(self: std::pin::Pin<&mut Self>, _: Message) -> Result<(), ()> {
            unreachable!()
        }
        fn poll_flush(
            self: std::pin::Pin<&mut Self>,
            _: &mut std::task::Context<'_>,
        ) -> std::task::Poll<Result<(), ()>> {
            std::task::Poll::Pending
        }
        fn poll_close(
            self: std::pin::Pin<&mut Self>,
            _: &mut std::task::Context<'_>,
        ) -> std::task::Poll<Result<(), ()>> {
            std::task::Poll::Ready(Ok(()))
        }
    }
    #[tokio::test]
    async fn congested_transport_has_a_finite_send_deadline() {
        let start = std::time::Instant::now();
        assert!(send(&mut BlockedSink, json!({"type":"audio"}))
            .await
            .is_err());
        assert!(start.elapsed() < Duration::from_secs(3));
    }
    #[test]
    fn delayed_input_and_muted_resume_share_a_monotonic_origin() {
        let origin = std::time::Instant::now();
        let mut mic = Clock::default();
        let mut system = Clock::default();
        mic.align_restart(origin + Duration::from_millis(100), origin, 1600);
        system.align_restart(origin + Duration::from_millis(2100), origin, 1600);
        assert_eq!(mic.packet(0, &[0; 3200])["sample_start"], 0);
        assert_eq!(system.packet(1, &[0; 3200])["sample_start"], 32000);
        // Continuous packets use exact PCM lengths, independent of callback scheduling jitter.
        assert_eq!(system.packet(1, &[0; 3200])["sample_start"], 33600);
        mic.align_restart(origin + Duration::from_millis(30100), origin, 1600);
        assert_eq!(mic.packet(0, &[0; 3200])["sample_start"], 480000);
        assert_eq!(mic.seq, 2);
    }
}

#[cfg(test)]
mod connection_tests;

#[cfg(test)]
mod soak_tests;
