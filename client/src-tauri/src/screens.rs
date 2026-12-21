//! Private screenshot transport; independent from the PCM queue and model tasks.
use super::*;

#[derive(Clone, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct ScreenSnapshot {
    enabled: bool,
    mode: String,
    state: String,
    message: String,
    saved_count: u64,
    dropped_count: u64,
    meeting_id: Option<String>,
    meeting_suppressed: bool,
    preview_revision: u64,
}
impl Default for ScreenSnapshot {
    fn default() -> Self {
        Self {
            enabled: false,
            mode: "both".into(),
            state: "off".into(),
            message: "공유 화면 캡처 꺼짐".into(),
            saved_count: 0,
            dropped_count: 0,
            meeting_id: None,
            meeting_suppressed: false,
            preview_revision: 0,
        }
    }
}
#[derive(Clone)]
struct Context {
    meeting_id: String,
    session_id: String,
    endpoint: String,
    token: String,
    started_at: f64,
    session_started_at: f64,
}
#[derive(Clone, Serialize, Deserialize)]
struct Preference {
    enabled: bool,
    mode: String,
}
#[derive(Clone, Serialize)]
#[serde(rename_all = "camelCase")]
struct Thumbnail {
    id: String,
    thumbnail_base64: String,
}
#[derive(Serialize)]
#[serde(rename_all = "camelCase")]
pub struct Preview {
    meeting_id: Option<String>,
    revision: u64,
    thumbnails: Vec<Thumbnail>,
}
#[derive(Default)]
struct InnerScreen {
    status: ScreenSnapshot,
    context: Option<Context>,
    live: bool,
    epoch: u64,
    earliest_at: f64,
    quota_exhausted: bool,
    upload_error: Option<String>,
    thumbnails: Vec<Thumbnail>,
}
impl InnerScreen {
    fn context(&mut self, meeting_id: &str, session_id: &str, endpoint: &str, token: &str) {
        let same = self
            .context
            .as_ref()
            .is_some_and(|c| c.meeting_id == meeting_id);
        let started_at = if same {
            self.context.as_ref().unwrap().started_at
        } else {
            now()
        };
        if !same {
            self.status.saved_count = 0;
            self.status.dropped_count = 0;
            self.quota_exhausted = false;
            self.upload_error = None;
            self.status.meeting_suppressed = false;
            self.thumbnails.clear();
        }
        self.status.meeting_id = Some(meeting_id.into());
        self.status.preview_revision += 1;
        self.epoch += 1;
        self.earliest_at = now();
        self.context = Some(Context {
            meeting_id: meeting_id.into(),
            session_id: session_id.into(),
            endpoint: endpoint.into(),
            token: token.into(),
            started_at,
            session_started_at:now(),
        });
    }
    fn clear(&mut self) {
        self.live = false;
        self.epoch += 1;
        self.context = None;
        self.status.meeting_id = None;
        self.status.saved_count = 0;
        self.status.dropped_count = 0;
        self.status.meeting_suppressed = false;
        self.quota_exhausted = false;
        self.upload_error = None;
        self.status.state = if self.status.enabled {
            "waiting"
        } else {
            "off"
        }
        .into();
        self.status.message = if self.status.enabled {
            "회의 시작 후 공유 화면을 기다립니다."
        } else {
            "공유 화면 캡처 꺼짐"
        }
        .into();
        self.status.preview_revision += 1;
        self.thumbnails.clear();
    }
    fn suppress(&mut self, suppressed: bool) {
        self.status.meeting_suppressed = suppressed;
        self.epoch += 1;
        self.earliest_at = now();
        self.status.state = if suppressed { "off" } else { "waiting" }.into();
        self.status.message = if suppressed {
            "이번 회의의 화면 캡처를 껐습니다. 기본 설정은 유지됩니다."
        } else {
            "공유 화면을 기다립니다."
        }
        .into();
    }
    fn accept(&mut self, frame: &Frame, result: &Value) -> bool {
        if self.epoch != frame.epoch || !active(self) {
            return false;
        }
        self.status.saved_count += 1;
        self.upload_error = None;
        if let (Some(id), Some(thumbnail)) = (
            result["id"].as_str(),
            frame.value["thumbnail_base64"].as_str(),
        ) {
            // Native thumbnails are bounded to 96 KiB; never retain full JPEGs.
            if thumbnail.len() <= 128 * 1024 && !self.thumbnails.iter().any(|item| item.id == id) {
                self.thumbnails.push(Thumbnail {
                    id: id.into(),
                    thumbnail_base64: thumbnail.into(),
                });
                if self.thumbnails.len() > 3 {
                    self.thumbnails.remove(0);
                }
            }
        }
        self.status.preview_revision += 1;
        self.status.state = "capturing".into();
        self.status.message = "공유 화면을 회의 기록에 저장했습니다.".into();
        true
    }
    fn phase(&mut self, value: &Value) -> bool {
        let live = value["phase"] == "live" && value["paused"] != true;
        if self.live == live {
            return false;
        }
        self.live = live;
        self.epoch += 1;
        self.earliest_at = now();
        true
    }
    fn native_status(&mut self, value: &Value) {
        if self.status.enabled && !self.status.meeting_suppressed && !self.quota_exhausted {
            // Detecting a frame does not mean it reached the server. Keep the
            // last delivery failure until a current upload is acknowledged.
            if let Some(error) = &self.upload_error {
                if !matches!(value["state"].as_str(), Some("permission" | "error")) {
                    self.status.state = "error".into();
                    self.status.message = error.clone();
                    return;
                }
            }
            self.status.state = value["state"].as_str().unwrap_or("waiting").into();
            self.status.message = value["message"].as_str().unwrap_or("공유 화면 감지 대기").into();
        }
    }
    fn upload_failed(&mut self, epoch: u64, error: String) -> bool {
        if self.epoch != epoch || !active(self) { return false; }
        let quota = error.contains("200장") || error.contains("64MiB");
        self.status.dropped_count += 1;
        self.quota_exhausted = quota;
        self.status.state = if quota { "limit" } else { "error" }.into();
        self.status.message = error.clone();
        self.upload_error = Some(error);
        true
    }
    fn frame(&self, value: Value) -> Option<Frame> {
        if !admissible(self, value["captured_at"].as_f64()?) {
            return None;
        }
        Some(Frame {
            epoch: self.epoch,
            context: self.context.clone()?,
            value,
        })
    }
}
pub struct ScreenState(Mutex<InnerScreen>);
static CHANGED: OnceLock<tokio::sync::Notify> = OnceLock::new();
fn invalidate_uploads() {
    CHANGED
        .get_or_init(tokio::sync::Notify::new)
        .notify_waiters();
}
fn acknowledge(value: &Value, success: bool) {
    if let Some(id) = value["capture_id"]
        .as_str()
        .and_then(|id| std::ffi::CString::new(id).ok())
    {
        unsafe {
            screen_ack_snapshot(id.as_ptr(), success as i32);
        }
    }
}
struct Frame {
    epoch: u64,
    context: Context,
    value: Value,
}
impl Frame {
    async fn upload(&mut self) -> Result<Value, String> {
        self.upload_with_deadline(Duration::from_secs(20)).await
    }
    async fn upload_with_deadline(&mut self, deadline: Duration) -> Result<Value, String> {
        self.value["op"] = json!("add_snapshot");
        self.value["meeting_id"] = json!(self.context.meeting_id);
        self.value["session_id"] = json!(self.context.session_id);
        let captured = self.value["captured_at"]
            .as_f64()
            .unwrap_or(self.context.started_at);
        self.value["elapsed_ms"] =
            json!(((captured - self.context.started_at).max(0.) * 1000.).round() as u64);
        self.value["session_sample"]=json!(((captured-self.context.session_started_at).max(0.)*16000.).round() as u64);
        // Pings reset library inactivity, so bound the entire snapshot request,
        // including connect/send. This stays below the native 45s ACK expiry.
        tokio::time::timeout(deadline, library::request_with_token(
            &self.context.endpoint,
            &self.context.token,
            self.value.clone(),
        ))
        .await
        .map_err(|_| "화면 저장 응답이 지연되어 전송을 중단했습니다. 다음 감지에서 다시 시도합니다.".to_owned())?
    }
}
#[derive(Clone)]
struct Bridge {
    app: tauri::AppHandle,
    sender: mpsc::Sender<Frame>,
}
static SCREEN_BRIDGE: OnceLock<Mutex<Option<Bridge>>> = OnceLock::new();
extern "C" {
    fn screen_ack_snapshot(capture_id: *const c_char, success: i32);
    fn screen_set_callback(callback: extern "C" fn(*const c_char));
    fn screen_set_enabled(enabled: i32);
    fn screen_set_active(active: i32);
    fn screen_set_mode(mode: i32);
    fn screen_show_picker();
    fn screen_request_permissions();
}
fn notify(app: &tauri::AppHandle) {
    let value = app.state::<ScreenState>().0.lock().unwrap().status.clone();
    let _ = app.emit("screen-capture-state", value);
}
fn now() -> f64 {
    std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .unwrap_or_default()
        .as_secs_f64()
}
fn admissible(inner: &InnerScreen, captured: f64) -> bool {
    active(inner) && captured.is_finite() && captured >= inner.earliest_at
}
fn active(inner: &InnerScreen) -> bool {
    inner.status.enabled
        && !inner.status.meeting_suppressed
        && inner.live
        && inner.context.is_some()
        && !inner.quota_exhausted
}
fn native_mode(mode: &str) -> i32 {
    match mode {
        "selected" => 1,
        "both" => 2,
        _ => 0,
    }
}
fn preference_path(app: &tauri::AppHandle) -> Result<std::path::PathBuf, String> {
    Ok(app
        .path()
        .app_config_dir()
        .map_err(|_| "화면 캡처 설정 경로를 찾지 못했습니다.")?
        .join("screen-capture.json"))
}
pub fn setup(app: &tauri::AppHandle) {
    let preference = preference_path(app)
        .ok()
        .and_then(|p| std::fs::read(p).ok())
        .and_then(|bytes| serde_json::from_slice::<Preference>(&bytes).ok())
        .filter(|v| ["auto", "selected", "both"].contains(&v.mode.as_str()));
    let mut status = ScreenSnapshot::default();
    if let Some(value) = preference {
        status.enabled = value.enabled;
        status.mode = value.mode;
        if status.enabled {
            status.state = "waiting".into();
            status.message = "회의 시작 후 공유 화면을 기다립니다.".into();
        }
    }
    app.manage(ScreenState(Mutex::new(InnerScreen {
        status: status.clone(),
        ..Default::default()
    })));
    let (sender, mut receiver) = mpsc::channel::<Frame>(1);
    *SCREEN_BRIDGE
        .get_or_init(|| Mutex::new(None))
        .lock()
        .unwrap() = Some(Bridge {
        app: app.clone(),
        sender,
    });
    unsafe {
        screen_set_callback(screen_callback);
        screen_set_mode(native_mode(&status.mode));
        screen_set_enabled(status.enabled as i32);
        screen_set_active(0);
    }
    let handle = app.clone();
    tauri::async_runtime::spawn(async move {
        while let Some(mut frame) = receiver.recv().await {
            if !current(&handle, frame.epoch) {
                acknowledge(&frame.value, false);
                continue;
            }
            let changed = CHANGED.get_or_init(tokio::sync::Notify::new).notified();
            tokio::pin!(changed);
            changed.as_mut().enable();
            if !current(&handle, frame.epoch) {
                acknowledge(&frame.value, false);
                continue;
            }
            let result = tokio::select! {
                biased;
                _ = &mut changed => { acknowledge(&frame.value, false); continue; }
                result = frame.upload() => result,
            };
            acknowledge(&frame.value, result.is_ok());
            match result {
                Ok(result) if current(&handle, frame.epoch) => {
                    {
                        let owned = handle.state::<ScreenState>();
                        let mut inner = owned.0.lock().unwrap();
                        inner.accept(&frame, &result);
                    }
                    notify(&handle);
                }
                Err(error) => {
                    let quota = {
                        let owned = handle.state::<ScreenState>();
                        let mut inner = owned.0.lock().unwrap();
                        if !inner.upload_failed(frame.epoch, error) { continue; }
                        inner.quota_exhausted
                    };
                    if quota {
                        unsafe {
                            screen_set_active(0);
                        }
                    }
                    notify(&handle);
                }
                _ => {}
            }
        }
    });
}
fn current(app: &tauri::AppHandle, epoch: u64) -> bool {
    let owned = app.state::<ScreenState>();
    let inner = owned.0.lock().unwrap();
    inner.epoch == epoch && active(&inner)
}
extern "C" fn screen_callback(raw: *const c_char) {
    if raw.is_null() {
        return;
    }
    // The native producer owns a bounded UTF-8 JSON buffer for this call only.
    let bytes = unsafe { CStr::from_ptr(raw) }.to_bytes();
    if bytes.len() > 2 * 1024 * 1024 {
        return;
    }
    let Ok(value) = serde_json::from_slice::<Value>(bytes) else {
        return;
    };
    let bridge = SCREEN_BRIDGE
        .get_or_init(|| Mutex::new(None))
        .lock()
        .unwrap()
        .clone();
    let Some(bridge) = bridge else {
        return;
    };
    if value["type"] == "screen.status" {
        {
            let owned = bridge.app.state::<ScreenState>();
            let mut inner = owned.0.lock().unwrap();
            inner.native_status(&value);
        }
        notify(&bridge.app);
        return;
    }
    if value["type"] != "screen.snapshot" {
        return;
    }
    let frame = {
        let owned = bridge.app.state::<ScreenState>();
        let inner = owned.0.lock().unwrap();
        let Some(frame) = inner.frame(value) else {
            return;
        };
        frame
    };
    if let Err(error) = bridge.sender.try_send(frame) {
        let frame = error.into_inner();
        acknowledge(&frame.value, false);
        let changed = {
            let owned = bridge.app.state::<ScreenState>();
            let mut inner = owned.0.lock().unwrap();
            inner.upload_failed(frame.epoch, "화면 전송이 지연되어 한 장을 건너뛰었습니다. 오래된 화면을 쌓지 않습니다.".into())
        };
        if changed {
            notify(&bridge.app);
        }
    }
}

pub fn set_context(
    app: &tauri::AppHandle,
    meeting_id: &str,
    session_id: &str,
    endpoint: &str,
    token: &str,
) {
    {
        let owned = app.state::<ScreenState>();
        let mut inner = owned.0.lock().unwrap();
        inner.context(meeting_id, session_id, endpoint, token);
    }
    invalidate_uploads();
    let enabled = app.state::<ScreenState>().0.lock().unwrap().status.enabled;
    unsafe {
        screen_set_enabled(enabled as i32);
    }
    notify(app);
}
fn phase_operation(inner: &mut InnerScreen, value: &Value) -> Option<bool> {
    if !inner.phase(value) {
        return None;
    }
    if !inner.live && inner.status.enabled && !inner.status.meeting_suppressed {
        inner.status.state = "waiting".into();
        inner.status.message =
            "캡처 대기 · 회의 일시정지·종료 중에는 화면을 저장하지 않습니다.".into();
    }
    Some(active(inner))
}
pub fn phase_changed(app: &tauri::AppHandle, value: &Value) {
    let changed = {
        let owned = app.state::<ScreenState>();
        let mut inner = owned.0.lock().unwrap();
        let Some(running) = phase_operation(&mut inner, value) else {
            return;
        };
        running
    };
    invalidate_uploads();
    unsafe {
        screen_set_active(changed as i32);
    }
    notify(app);
}
pub fn suspend(app: &tauri::AppHandle) {
    {
        let owned = app.state::<ScreenState>();
        let mut inner = owned.0.lock().unwrap();
        inner.live = false;
        inner.epoch += 1;
        if inner.status.enabled && !inner.status.meeting_suppressed {
            inner.status.state = "waiting".into();
            inner.status.message =
                "캡처 중지 · 일시정지·종료 중에는 화면을 저장하지 않습니다.".into();
        }
    }
    invalidate_uploads();
    unsafe {
        screen_set_active(0);
    }
    notify(app);
}
pub fn clear_context(app: &tauri::AppHandle) {
    suspend(app);
    {
        let owned = app.state::<ScreenState>();
        let mut inner = owned.0.lock().unwrap();
        inner.clear();
    }
    // Ended meetings must forget the manually selected target. The persisted
    // opt-in preference is reapplied only after the next saved session is ready.
    unsafe {
        screen_set_enabled(0);
    }
    notify(app);
}
#[tauri::command]
pub fn screen_capture_state(state: tauri::State<ScreenState>) -> ScreenSnapshot {
    state.0.lock().unwrap().status.clone()
}
#[tauri::command]
pub fn screen_capture_preview(state: tauri::State<ScreenState>) -> Preview {
    let inner = state.0.lock().unwrap();
    Preview {
        meeting_id: inner.status.meeting_id.clone(),
        revision: inner.status.preview_revision,
        thumbnails: inner.thumbnails.clone(),
    }
}
#[tauri::command]
pub fn screen_capture_meeting_off(
    app: tauri::AppHandle,
    state: tauri::State<ScreenState>,
    suppressed: bool,
) -> Result<ScreenSnapshot, String> {
    let result = meeting_suppression(&state.0, suppressed, |running| unsafe {
        screen_set_active(running as i32);
    })?;
    notify(&app);
    Ok(result)
}
// Shared by the command and headless transport harness; the injected effect is
// the native capture gate, never a separate simulation of suppression rules.
fn meeting_suppression(
    state: &Mutex<InnerScreen>,
    suppressed: bool,
    native: impl FnOnce(bool),
) -> Result<ScreenSnapshot, String> {
    let (running, result) = {
        let mut inner = state.lock().unwrap();
        if inner.context.is_none() {
            return Err("저장이 확인된 회의에서 사용할 수 있습니다.".into());
        }
        inner.suppress(suppressed);
        (active(&inner), inner.status.clone())
    };
    invalidate_uploads();
    native(running);
    Ok(result)
}

#[tauri::command]
pub fn screen_capture_configure(
    app: tauri::AppHandle,
    state: tauri::State<ScreenState>,
    enabled: Option<bool>,
    mode: Option<String>,
) -> Result<ScreenSnapshot, String> {
    if mode
        .as_ref()
        .is_some_and(|v| !["auto", "selected", "both"].contains(&v.as_str()))
    {
        return Err("화면 캡처 모드를 확인해 주세요.".into());
    }
    let mut preference = {
        let inner = state.0.lock().unwrap();
        Preference {
            enabled: enabled.unwrap_or(inner.status.enabled),
            mode: mode.unwrap_or_else(|| inner.status.mode.clone()),
        }
    };
    let path = preference_path(&app)?;
    std::fs::create_dir_all(path.parent().unwrap())
        .map_err(|_| "화면 캡처 설정 폴더를 만들지 못했습니다.")?;
    let temp = path.with_extension("tmp");
    std::fs::write(&temp, serde_json::to_vec(&preference).unwrap())
        .map_err(|_| "화면 캡처 설정을 저장하지 못했습니다.")?;
    std::fs::rename(temp, path).map_err(|_| "화면 캡처 설정을 저장하지 못했습니다.")?;
    let running = {
        let mut inner = state.0.lock().unwrap();
        inner.status.enabled = preference.enabled;
        if !preference.enabled { inner.upload_error = None; }
        inner.status.mode = std::mem::take(&mut preference.mode);
        inner.epoch += 1;
        inner.earliest_at = now();
        inner.status.state = if inner.status.enabled {
            "waiting"
        } else {
            "off"
        }
        .into();
        inner.status.message = if inner.status.enabled {
            "공유 화면을 기다립니다. 감지되지 않으면 창을 직접 선택해 주세요."
        } else {
            "공유 화면 캡처 꺼짐"
        }
        .into();
        active(&inner)
    };
    let value = state.0.lock().unwrap().status.clone();
    invalidate_uploads();
    unsafe {
        screen_set_mode(native_mode(&value.mode));
        screen_set_enabled(value.enabled as i32);
        screen_set_active(running as i32);
    }
    notify(&app);
    Ok(value)
}
#[tauri::command]
pub fn screen_capture_pick_window(
    app: tauri::AppHandle,
    state: tauri::State<ScreenState>,
    combined: Option<bool>,
) -> Result<(), String> {
    if !state.0.lock().unwrap().status.enabled {
        return Err("화면 캡처를 먼저 켜 주세요.".into());
    }
    screen_capture_configure(
        app,
        state,
        None,
        Some(if combined.unwrap_or(false) {
            "both".into()
        } else {
            "selected".into()
        }),
    )?;
    unsafe {
        screen_show_picker();
    }
    Ok(())
}
#[tauri::command]
pub fn screen_capture_permissions() {
    unsafe {
        screen_request_permissions();
    }
}

#[cfg(test)]
#[derive(Clone)]
pub(super) struct HeadlessScreenHarness(Arc<Mutex<InnerScreen>>, Arc<AtomicBool>);
#[cfg(test)]
impl HeadlessScreenHarness {
    pub fn new(enabled: bool) -> Self {
        let mut inner = InnerScreen::default();
        inner.status.enabled = enabled;
        Self(
            Arc::new(Mutex::new(inner)),
            Arc::new(AtomicBool::new(false)),
        )
    }
    pub fn lifecycle(&self, event: ScreenLifecycle) {
        let mut inner = self.0.lock().unwrap();
        match event {
            ScreenLifecycle::Context {
                meeting_id,
                session_id,
                endpoint,
                token,
            } => inner.context(&meeting_id, &session_id, &endpoint, &token),
            ScreenLifecycle::Phase(value) => {
                if let Some(running) = phase_operation(&mut inner, &value) {
                    self.1.store(running, Ordering::Release);
                }
            }
            ScreenLifecycle::Clear => {
                inner.clear();
                self.1.store(false, Ordering::Release);
            }
        }
    }
    pub fn suppress(&self, suppressed: bool) -> Result<ScreenSnapshot, String> {
        meeting_suppression(&self.0, suppressed, |running| {
            self.1.store(running, Ordering::Release)
        })
    }
    pub fn native_active(&self) -> bool {
        self.1.load(Ordering::Acquire)
    }
    pub fn globally_enabled(&self) -> bool {
        self.0.lock().unwrap().status.enabled
    }
    pub async fn inject(&self, value: Value) -> Result<Option<Value>, String> {
        let Some(mut frame) = self.0.lock().unwrap().frame(value) else {
            return Ok(None);
        };
        let result = frame.upload().await;
        let mut inner = self.0.lock().unwrap();
        if inner.epoch == frame.epoch && active(&inner) {
            match &result {
                Ok(value) => {
                    inner.accept(&frame, value);
                }
                Err(error) => { inner.upload_failed(frame.epoch, error.clone()); },
            }
        }
        result.map(Some)
    }
    pub fn status(&self) -> (u64, u64) {
        let inner = self.0.lock().unwrap();
        (inner.status.saved_count, inner.status.dropped_count)
    }
}
#[cfg(test)]
mod tests {
    use super::*;
    fn live_screen() -> InnerScreen {
        let mut inner = InnerScreen::default();
        inner.status.enabled = true;
        inner.context("meeting", "session", "ws://127.0.0.1/ws", "synthetic-test");
        inner.phase(&json!({"phase":"live"}));
        inner
    }
    #[test]
    fn upload_failure_survives_native_scans_until_persisted_success() {
        let mut inner = live_screen();
        assert!(inner.upload_failed(inner.epoch, "화면 저장 응답 지연".into()));
        for state in ["waiting", "capturing", "selected"] {
            inner.native_status(&json!({"state":state,"message":"정상 감지 상태"}));
            assert_eq!(inner.status.state, "error");
            assert_eq!(inner.status.message, "화면 저장 응답 지연");
        }
        assert_eq!(inner.status.dropped_count, 1);
        // Native permission errors are actionable and must not be hidden.
        inner.native_status(&json!({"state":"permission","message":"화면 기록 권한 필요"}));
        assert_eq!(inner.status.state, "permission");
        let frame = inner.frame(json!({"captured_at":now()+1.})).unwrap();
        assert!(inner.accept(&frame, &json!({"id":"S000001"})));
        inner.native_status(&json!({"state":"capturing","message":"공유 화면 감지 중"}));
        assert_eq!(inner.status.state, "capturing");
        assert_eq!(inner.status.saved_count, 1);
    }
    #[test]
    fn old_delivery_failure_cannot_poison_new_meeting_or_clear_quota() {
        let mut inner = live_screen();
        let old_epoch = inner.epoch;
        inner.upload_failed(old_epoch, "전송 실패".into());
        inner.context("meeting", "reconnected", "ws://127.0.0.1/ws", "synthetic-test");
        inner.native_status(&json!({"state":"capturing"}));
        assert_eq!(inner.status.state, "error");
        assert!(!inner.upload_failed(old_epoch, "오래된 실패".into()));
        assert_eq!(inner.status.dropped_count, 1);
        inner.context("next", "next-session", "ws://127.0.0.1/ws", "synthetic-test");
        inner.native_status(&json!({"state":"capturing"}));
        assert_eq!(inner.status.state, "capturing");
        assert_eq!(inner.status.dropped_count, 0);
        inner.upload_failed(inner.epoch, "회의당 200장 제한".into());
        inner.native_status(&json!({"state":"capturing"}));
        assert_eq!(inner.status.state, "limit");
        assert!(!active(&inner));
        inner.clear();
        assert!(inner.upload_error.is_none());
    }
    #[tokio::test]
    async fn snapshot_upload_has_total_deadline_even_while_peer_sends_pings() {
        let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
        let endpoint = format!("ws://{}/ws", listener.local_addr().unwrap());
        let peer = tokio::spawn(async move {
            let (tcp, _) = listener.accept().await.unwrap();
            let mut socket = tokio_tungstenite::accept_async(tcp).await.unwrap();
            let request = socket.next().await.unwrap().unwrap();
            let Message::Text(text) = request else { panic!("snapshot request missing") };
            assert_eq!(serde_json::from_str::<Value>(&text).unwrap()["op"], "add_snapshot");
            let mut ticks = tokio::time::interval(Duration::from_millis(10));
            loop {
                tokio::select! {
                    _ = ticks.tick() => if socket.send(Message::Ping(vec![1].into())).await.is_err() { break; },
                    frame = socket.next() => if !matches!(frame, Some(Ok(Message::Pong(_)))) { break; },
                }
            }
            // The same worker must accept the next current frame after timeout.
            let (tcp, _) = listener.accept().await.unwrap();
            let mut socket = tokio_tungstenite::accept_async(tcp).await.unwrap();
            let request = socket.next().await.unwrap().unwrap();
            assert!(matches!(request, Message::Text(_)));
            socket.send(Message::Text(json!({"ok":true,"result":{"id":"S000001"}}).to_string().into())).await.unwrap();
        });
        let mut inner = live_screen();
        inner.context.as_mut().unwrap().endpoint = endpoint;
        let mut frame = inner.frame(json!({"captured_at":now()+1.})).unwrap();
        let result = tokio::time::timeout(Duration::from_secs(1),
            frame.upload_with_deadline(Duration::from_millis(80))).await;
        if result.is_err() { peer.abort(); }
        let error = result.expect("pings kept snapshot upload alive past its deadline").unwrap_err();
        assert!(error.contains("화면 저장 응답"), "{error}");
        let result = tokio::time::timeout(Duration::from_secs(1), frame.upload()).await.unwrap().unwrap();
        assert_eq!(result["id"], "S000001");
        peer.await.unwrap();
    }
    #[test]
    fn ending_captured_suppressed_meeting_clears_fields_before_unsaved_meeting() {
        let mut inner = InnerScreen::default();
        inner.status.enabled = true;
        inner.context("saved", "s", "ws://127.0.0.1/ws", "private");
        inner.phase(&json!({"phase":"live"}));
        let frame = inner
            .frame(json!({"captured_at":now()+1.,"thumbnail_base64":"thumb"}))
            .unwrap();
        inner.accept(&frame, &json!({"id":"S1"}));
        inner.status.dropped_count = 2;
        inner.suppress(true);
        inner.clear();
        // An unsaved meeting receives phase changes but never a saved context.
        inner.phase(&json!({"phase":"live"}));
        assert_eq!(inner.status.saved_count, 0);
        assert_eq!(inner.status.dropped_count, 0);
        assert!(!inner.status.meeting_suppressed);
        assert!(inner.status.meeting_id.is_none());
        assert!(inner.thumbnails.is_empty());
        assert!(inner.status.enabled);
        assert!(!active(&inner));
        assert!(inner.frame(json!({"captured_at":now()+1.})).is_none());
    }
    #[test]
    fn meeting_opt_out_survives_reconnect_and_resume_but_new_meeting_resets_it() {
        let mut inner = InnerScreen::default();
        inner.status.enabled = true;
        inner.context("meeting", "session-a", "ws://127.0.0.1/ws", "private");
        inner.phase(&json!({"phase":"live"}));
        assert!(active(&inner));
        inner.suppress(true);
        let old = inner.epoch;
        assert!(!active(&inner));
        inner.phase(&json!({"phase":"paused"}));
        inner.context("meeting", "session-b", "ws://127.0.0.1/ws", "private");
        inner.phase(&json!({"phase":"live"}));
        assert!(inner.epoch > old);
        assert!(!active(&inner));
        assert!(inner.status.enabled);
        assert!(inner.status.meeting_suppressed);
        inner.context("next", "session-c", "ws://127.0.0.1/ws", "private");
        assert!(active(&inner));
        assert!(!inner.status.meeting_suppressed);
    }
    #[test]
    fn preview_contains_only_last_three_persisted_current_epoch_thumbnails() {
        let mut inner = InnerScreen::default();
        inner.status.enabled = true;
        inner.context("meeting", "session", "ws://127.0.0.1/ws", "private");
        inner.phase(&json!({"phase":"live"}));
        let stale = inner.frame(json!({"captured_at":now()+1.,"thumbnail_base64":"old", "jpeg_base64":"full-private"})).unwrap();
        for n in 0..5 {
            let frame = inner.frame(json!({"captured_at":now()+1.,"thumbnail_base64":format!("thumb{n}"),"jpeg_base64":"full-private"})).unwrap();
            assert!(inner.accept(&frame, &json!({"id":format!("S{n}")})));
        }
        assert_eq!(inner.status.saved_count, 5);
        assert_eq!(
            inner
                .thumbnails
                .iter()
                .map(|t| t.id.as_str())
                .collect::<Vec<_>>(),
            vec!["S2", "S3", "S4"]
        );
        let public = serde_json::to_string(&inner.status).unwrap();
        assert!(!public.contains("thumb"));
        assert!(!public.contains("private"));
        inner.context("next", "session-b", "ws://127.0.0.1/ws", "private");
        assert!(!inner.accept(&stale, &json!({"id":"old"})));
        assert!(inner.thumbnails.is_empty());
        assert_eq!(inner.status.saved_count, 0);
        let frame = inner
            .frame(json!({"captured_at":now()+1.,"thumbnail_base64":"valid"}))
            .unwrap();
        inner.clear();
        assert!(!inner.accept(&frame, &json!({"id":"S1"})));
        assert!(inner.status.meeting_id.is_none());
    }
    #[test]
    fn defaults_never_capture_before_explicit_enable_and_live_saved_session() {
        let mut inner = InnerScreen::default();
        assert!(!active(&inner));
        inner.status.enabled = true;
        inner.live = true;
        assert!(!active(&inner));
        inner.context = Some(Context {
            meeting_id: "m".into(),
            session_id: "s".into(),
            endpoint: "ws://127.0.0.1/ws".into(),
            token: "private-test".into(),
            started_at: 0.,
            session_started_at:0.,
        });
        assert!(active(&inner));
        inner.live = false;
        assert!(!active(&inner));
        inner.live = true;
        inner.status.enabled = false;
        assert!(!active(&inner));
    }
    #[test]
    fn frame_acquisition_must_follow_latest_resume_and_session_boundary() {
        let mut inner = InnerScreen::default();
        inner.status.enabled = true;
        inner.live = true;
        inner.context = Some(Context {
            meeting_id: "m".into(),
            session_id: "s".into(),
            endpoint: "ws://127.0.0.1/ws".into(),
            token: "secret".into(),
            started_at: 10.,
            session_started_at:10.,
        });
        inner.earliest_at = 20.;
        assert!(!admissible(&inner, 19.999));
        assert!(admissible(&inner, 20.));
        assert!(!admissible(&inner, f64::NAN));
        assert!(!admissible(&inner, f64::INFINITY));
        inner.live = false;
        assert!(!admissible(&inner, 21.));
        inner.live = true;
        inner.earliest_at = 30.;
        assert!(!admissible(&inner, 21.));
        assert!(admissible(&inner, 30.));
        inner.context = None;
        assert!(!admissible(&inner, 31.));
    }
    #[test]
    fn public_screen_state_does_not_serialize_private_context() {
        let text = serde_json::to_string(&ScreenSnapshot::default()).unwrap();
        assert!(!text.contains("token"));
        assert!(!text.contains("endpoint"));
        assert!(text.contains("savedCount"));
    }
}
