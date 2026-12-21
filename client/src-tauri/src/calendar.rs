//! Opt-in EventKit reads. Calendar objects live in Swift; only user-selected
//! title/time can later be copied to the existing preparation API by the UI.
use super::*;
use std::collections::{BTreeMap, BTreeSet, HashMap};
use std::sync::{atomic::AtomicU64, OnceLock};

#[derive(Clone, Serialize, Deserialize, Debug, PartialEq)]
#[serde(rename_all = "camelCase")]
pub struct Calendar {
    pub key: String,
    pub title: String,
    pub source: String,
}
#[derive(Clone, Serialize, Deserialize, Debug, PartialEq)]
#[serde(rename_all = "camelCase")]
pub struct Event {
    pub key: String,
    pub calendar_key: String,
    pub title: String,
    pub start: f64,
    pub end: f64,
    pub all_day: bool,
    pub join_url: Option<String>,
}
#[derive(Clone, Serialize, Deserialize, Debug, PartialEq)]
#[serde(rename_all = "camelCase")]
struct Read {
    authorization: String,
    calendars: Vec<Calendar>,
    events: Vec<Event>,
    read_at: f64,
    truncated: bool,
}
#[derive(Clone, Serialize, Deserialize, Debug)]
#[serde(rename_all = "camelCase")]
struct Preference {
    enabled: bool,
    #[serde(default = "yes")]
    reminders: bool,
    calendar_keys: Option<Vec<String>>,
    #[serde(default)]
    snoozed_until: f64,
}
fn yes() -> bool {
    true
}
impl Default for Preference {
    fn default() -> Self {
        Self {
            enabled: false,
            reminders: true,
            calendar_keys: None,
            snoozed_until: 0.,
        }
    }
}
#[derive(Clone, Serialize, Debug)]
#[serde(rename_all = "camelCase")]
pub struct Snapshot {
    enabled: bool,
    reminders: bool,
    calendar_keys: Option<Vec<String>>,
    snoozed_until: f64,
    authorization: String,
    calendars: Vec<Calendar>,
    events: Vec<Event>,
    read_at: f64,
    truncated: bool,
    reminder: Option<Event>,
    error: Option<String>,
}
struct Inner {
    preference: Preference,
    read: Read,
    epoch: u64,
    dismissed: BTreeMap<String, f64>,
    error: Option<String>,
    last_card: Option<String>,
}
pub struct CalendarState(Mutex<Inner>);
fn now() -> f64 {
    std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .unwrap_or_default()
        .as_secs_f64()
}
fn blank() -> Read {
    Read {
        authorization: "not_determined".into(),
        calendars: vec![],
        events: vec![],
        read_at: 0.,
        truncated: false,
    }
}
fn key(v: &str) -> bool {
    v.len() == 64
        && v.bytes()
            .all(|c| c.is_ascii_digit() || (b'a'..=b'f').contains(&c))
}
fn approved_url(value: &str) -> bool {
    let Ok(url) = url::Url::parse(value) else {
        return false;
    };
    let Some(host) = url.host_str() else {
        return false;
    };
    value.len() <= 4096
        && url.scheme() == "https"
        && url.username().is_empty()
        && url.password().is_none()
        && url.port_or_known_default() == Some(443)
        && [
            "teams.microsoft.com",
            "teams.live.com",
            "meet.google.com",
            "zoom.us",
            "webex.com",
            "app.slack.com",
        ]
        .iter()
        .any(|root| host == *root || host.ends_with(&format!(".{root}")))
}
fn valid_preference(p: &Preference) -> bool {
    p.snoozed_until.is_finite()
        && p.snoozed_until >= 0.
        && p.calendar_keys.as_ref().is_none_or(|keys| {
            keys.len() <= 256
                && keys.iter().all(|k| key(k))
                && keys.iter().collect::<BTreeSet<_>>().len() == keys.len()
        })
}
fn checked(mut read: Read, p: &Preference, time: f64) -> Result<Read, String> {
    let text = |s: &str, max| s.chars().count() <= max && !s.chars().any(char::is_control);
    if ![
        "authorized",
        "not_determined",
        "denied",
        "restricted",
        "write_only",
        "unavailable",
    ]
    .contains(&read.authorization.as_str())
        || !read.read_at.is_finite()
        || read.read_at < 0.
        || read.calendars.len() > 256
        || read.events.len() > 200
        || read
            .calendars
            .iter()
            .any(|c| !key(&c.key) || !text(&c.title, 200) || !text(&c.source, 120))
        || read.events.iter().any(|e| {
            !key(&e.key)
                || !key(&e.calendar_key)
                || !text(&e.title, 200)
                || !e.start.is_finite()
                || !e.end.is_finite()
                || e.start < 0.
                || e.end <= e.start
                || e.end > 253402214400.
                || e.join_url.as_ref().is_some_and(|url| !approved_url(url))
        })
    {
        return Err("캘린더 응답을 확인하지 못했습니다. 다시 불러와 주세요.".into());
    }
    if read.authorization != "authorized" {
        read.calendars.clear();
        read.events.clear();
        return Ok(read);
    }
    let calendars: BTreeSet<_> = read.calendars.iter().map(|c| c.key.clone()).collect();
    let mut seen = BTreeSet::new();
    read.events.retain(|e| {
        e.end > time
            && calendars.contains(&e.calendar_key)
            && p.calendar_keys
                .as_ref()
                .is_none_or(|selected| selected.contains(&e.calendar_key))
            && seen.insert(e.key.clone())
    });
    read.events
        .sort_by(|a, b| a.start.total_cmp(&b.start).then(a.key.cmp(&b.key)));
    Ok(read)
}
fn occurrence(e: &Event) -> String {
    format!("{}:{:.3}", e.key, e.start)
}
fn snapshot(s: &Inner, time: f64, recording: bool) -> Snapshot {
    let p = &s.preference;
    let fresh = p.enabled
        && s.read.authorization == "authorized"
        && time - s.read.read_at < 120.
        && s.read.read_at <= time + 5.
        && s.error.is_none();
    let events = if fresh {
        s.read
            .events
            .iter()
            .filter(|e| e.end > time)
            .cloned()
            .collect::<Vec<_>>()
    } else {
        vec![]
    };
    let reminder = if p.reminders && p.snoozed_until <= time && !recording {
        events
            .iter()
            .find(|e| {
                !e.all_day
                    && e.start <= time + 300.
                    && e.start >= time - 300.
                    && s.dismissed
                        .get(&occurrence(e))
                        .is_none_or(|until| *until <= time)
            })
            .cloned()
    } else {
        None
    };
    Snapshot {
        enabled: p.enabled,
        reminders: p.reminders,
        calendar_keys: p.calendar_keys.clone(),
        snoozed_until: p.snoozed_until,
        authorization: s.read.authorization.clone(),
        calendars: if p.enabled {
            s.read.calendars.clone()
        } else {
            vec![]
        },
        events,
        read_at: s.read.read_at,
        truncated: s.read.truncated,
        reminder,
        error: s.error.clone(),
    }
}
fn path(app: &tauri::AppHandle) -> Result<std::path::PathBuf, String> {
    Ok(app
        .path()
        .app_config_dir()
        .map_err(|_| "캘린더 설정 경로를 찾지 못했습니다.")?
        .join("calendar-preferences.json"))
}
fn persist(app: &tauri::AppHandle, p: &Preference) -> Result<(), String> {
    let path = path(app)?;
    std::fs::create_dir_all(path.parent().unwrap())
        .map_err(|_| "캘린더 설정을 저장하지 못했습니다.")?;
    let pending = path.with_extension("pending");
    std::fs::write(&pending, serde_json::to_vec(p).unwrap())
        .and_then(|_| std::fs::rename(pending, path))
        .map_err(|_| "캘린더 설정을 저장하지 못했습니다.".into())
}
fn current(app: &tauri::AppHandle) -> Snapshot {
    let active = app.state::<AppState>().0.busy.load(Ordering::Acquire);
    snapshot(
        &app.state::<CalendarState>().0.lock().unwrap(),
        now(),
        active,
    )
}
fn publish(app: &tauri::AppHandle) -> Snapshot {
    let value = current(app);
    let _ = app.emit("calendar-state", &value);
    super::tray::calendar_changed(app, value.reminder.as_ref());
    let expected = value.reminder.as_ref().map(occurrence);
    let changed = {
        let state = app.state::<CalendarState>();
        let mut inner = state.0.lock().unwrap();
        if inner.last_card == expected {
            false
        } else {
            inner.last_card = expected.clone();
            true
        }
    };
    if changed {
        show_reminder(app, expected);
    }
    value
}
static SERIAL: AtomicU64 = AtomicU64::new(1);
type Sender = tokio::sync::oneshot::Sender<Result<Read, String>>;
static PENDING: OnceLock<Mutex<HashMap<u64, Sender>>> = OnceLock::new();
fn pending() -> &'static Mutex<HashMap<u64, Sender>> {
    PENDING.get_or_init(|| Mutex::new(HashMap::new()))
}
struct Pending(u64);
impl Drop for Pending {
    fn drop(&mut self) {
        pending().lock().unwrap().remove(&self.0);
    }
}
#[cfg(target_os = "macos")]
unsafe extern "C" {
    fn meeting_calendar_read(
        id: u64,
        request: i32,
        selected: *const std::ffi::c_char,
        callback: extern "C" fn(u64, *const std::ffi::c_char),
    );
    fn meeting_calendar_forget();
    fn meeting_calendar_open_url(url: *const std::ffi::c_char) -> i32;
}
extern "C" fn receive(id: u64, raw: *const std::ffi::c_char) {
    let Some(sender) = pending().lock().unwrap().remove(&id) else {
        return;
    };
    let result = if raw.is_null() {
        Err("캘린더를 읽지 못했습니다.".into())
    } else {
        let bytes = unsafe { std::ffi::CStr::from_ptr(raw) }.to_bytes();
        if bytes.len() > 2_000_000 {
            Err("캘린더 응답이 너무 큽니다.".into())
        } else {
            serde_json::from_slice(bytes).map_err(|_| "캘린더를 읽지 못했습니다.".into())
        }
    };
    let _ = sender.send(result);
}
async fn native(request: bool, keys: &Option<Vec<String>>) -> Result<Read, String> {
    #[cfg(target_os = "macos")]
    {
        let id = SERIAL.fetch_add(1, Ordering::Relaxed);
        let (tx, rx) = tokio::sync::oneshot::channel();
        pending().lock().unwrap().insert(id, tx);
        let _guard = Pending(id);
        let keys = std::ffi::CString::new(serde_json::to_string(keys).unwrap()).unwrap();
        unsafe { meeting_calendar_read(id, i32::from(request), keys.as_ptr(), receive) };
        tokio::time::timeout(Duration::from_secs(45), rx)
            .await
            .map_err(|_| "캘린더 권한 확인이 지연되고 있습니다. 허용 후 다시 불러와 주세요.")?
            .map_err(|_| "캘린더 응답이 끊겼습니다.".to_string())?
    }
    #[cfg(not(target_os = "macos"))]
    {
        let _ = (request, keys);
        Err("macOS 캘린더만 지원합니다.".into())
    }
}
fn apply_read(inner: &mut Inner, epoch: u64, result: Result<Read, String>) {
    if inner.epoch == epoch && inner.preference.enabled {
        match result {
            Ok(value) => {
                inner.read = value;
                inner.error = None;
            }
            Err(error) => {
                inner.read.events.clear();
                inner.error = Some(error);
            }
        }
        inner.dismissed.retain(|_, until| *until > now());
    }
}
async fn refresh(app: &tauri::AppHandle, request: bool) -> Result<Snapshot, String> {
    let (epoch, preference) = {
        let state = app.state::<CalendarState>();
        let mut inner = state.0.lock().unwrap();
        if !inner.preference.enabled {
            return Ok(snapshot(&inner, now(), false));
        };
        inner.epoch += 1;
        (inner.epoch, inner.preference.clone())
    };
    let result = native(request, &preference.calendar_keys)
        .await
        .and_then(|value| checked(value, &preference, now()));
    {
        let state = app.state::<CalendarState>();
        let mut inner = state.0.lock().unwrap();
        apply_read(&mut inner, epoch, result);
    }
    Ok(publish(app))
}
#[tauri::command]
pub fn calendar_state(app: tauri::AppHandle) -> Snapshot {
    current(&app)
}
#[tauri::command]
pub async fn calendar_refresh(app: tauri::AppHandle) -> Result<Snapshot, String> {
    refresh(&app, false).await
}
#[tauri::command]
pub async fn calendar_configure(
    app: tauri::AppHandle,
    enabled: bool,
    calendar_keys: Option<Vec<String>>,
    reminders: Option<bool>,
) -> Result<Snapshot, String> {
    {
        let state = app.state::<CalendarState>();
        let mut s = state.0.lock().unwrap();
        let mut p = s.preference.clone();
        let connecting = enabled && !p.enabled;
        p.enabled = enabled;
        if let Some(keys) = calendar_keys {
            p.calendar_keys = Some(keys)
        };
        if let Some(value) = reminders {
            p.reminders = value
        };
        if !valid_preference(&p) {
            return Err("캘린더 선택을 확인해 주세요.".into());
        }
        persist(&app, &p)?;
        s.preference = p;
        s.epoch += 1;
        s.error = None;
        if !enabled || connecting {
            s.read = blank();
            s.dismissed.clear();
        }
    }
    #[cfg(target_os = "macos")]
    unsafe {
        meeting_calendar_forget();
    }
    publish(&app);
    if enabled {
        refresh(&app, true).await
    } else {
        Ok(current(&app))
    }
}
#[tauri::command]
pub fn calendar_dismiss(
    app: tauri::AppHandle,
    key: String,
    snooze: bool,
) -> Result<Snapshot, String> {
    let event = current(&app)
        .reminder
        .filter(|e| e.key == key)
        .ok_or("현재 일정 알림을 다시 확인해 주세요.")?;
    {
        let state = app.state::<CalendarState>();
        let mut s = state.0.lock().unwrap();
        if snooze {
            let mut p = s.preference.clone();
            p.snoozed_until = now() + 900.;
            persist(&app, &p)?;
            s.preference = p;
        } else {
            s.dismissed.insert(occurrence(&event), event.end);
        }
    }
    Ok(publish(&app))
}
#[tauri::command]
pub async fn calendar_event(app: tauri::AppHandle, key: String) -> Result<Event, String> {
    if !self::key(&key) {
        return Err("일정을 다시 선택해 주세요.".into());
    };
    let value = refresh(&app, false).await?;
    value
        .events
        .into_iter()
        .find(|e| e.key == key)
        .ok_or("일정이 변경되었거나 접근할 수 없습니다. 목록을 새로고침해 주세요.".into())
}
#[tauri::command]
pub async fn calendar_open(app: tauri::AppHandle, key: String) -> Result<(), String> {
    let event = calendar_event(app.clone(), key).await?;
    let url = event
        .join_url
        .filter(|url| approved_url(url))
        .ok_or("지원하는 회의 링크가 없습니다.".to_string())?;
    #[cfg(target_os = "macos")]
    {
        let (tx, rx) = tokio::sync::oneshot::channel();
        app.run_on_main_thread(move || {
            let c = std::ffi::CString::new(url).unwrap();
            let ok = unsafe { meeting_calendar_open_url(c.as_ptr()) } == 1;
            let _ = tx.send(ok);
        })
        .map_err(|_| "회의 링크를 열지 못했습니다.")?;
        if rx.await.unwrap_or(false) {
            Ok(())
        } else {
            Err("회의 링크를 열지 못했습니다.".into())
        }
    }
    #[cfg(not(target_os = "macos"))]
    {
        let _ = url;
        Err("macOS에서만 사용할 수 있습니다.".into())
    }
}
pub fn setup(app: &tauri::AppHandle) {
    let preference = path(app)
        .ok()
        .and_then(|p| std::fs::read(p).ok())
        .and_then(|b| serde_json::from_slice::<Preference>(&b).ok())
        .filter(valid_preference)
        .unwrap_or_default();
    app.manage(CalendarState(Mutex::new(Inner {
        preference,
        read: blank(),
        epoch: 0,
        dismissed: BTreeMap::new(),
        error: None,
        last_card: None,
    })));
    let app = app.clone();
    tauri::async_runtime::spawn(async move {
        loop {
            if current(&app).enabled {
                let _ = refresh(&app, false).await;
            }
            tokio::time::sleep(Duration::from_secs(30)).await;
        }
    });
}

#[cfg(test)]
mod tests {
    use super::*;
    fn event(id: char, start: f64) -> Event {
        Event {
            key: id.to_string().repeat(64),
            calendar_key: "c".repeat(64),
            title: "Design review".into(),
            start,
            end: start + 3600.,
            all_day: false,
            join_url: None,
        }
    }
    fn read(time: f64) -> Read {
        Read {
            authorization: "authorized".into(),
            calendars: vec![Calendar {
                key: "c".repeat(64),
                title: "Work".into(),
                source: "Account".into(),
            }],
            events: vec![event('a', time + 60.)],
            read_at: time,
            truncated: false,
        }
    }
    fn state(time: f64) -> Inner {
        Inner {
            preference: Preference {
                enabled: true,
                ..Default::default()
            },
            read: read(time),
            epoch: 1,
            dismissed: BTreeMap::new(),
            error: None,
            last_card: None,
        }
    }
    #[test]
    fn disabled_stale_and_running_meetings_never_propose_calendar_capture() {
        let time = 1700000000.;
        let mut s = state(time);
        assert!(snapshot(&s, time, false).reminder.is_some());
        assert!(snapshot(&s, time, true).reminder.is_none());
        assert!(snapshot(&s, time + 121., false).events.is_empty());
        s.preference.enabled = false;
        let v = snapshot(&s, time, false);
        assert!(v.events.is_empty() && v.calendars.is_empty() && v.reminder.is_none());
    }
    #[test]
    fn permission_revocation_and_explicit_empty_selection_cannot_fall_back_to_all() {
        let time = 1700000000.;
        let mut p = Preference {
            enabled: true,
            calendar_keys: Some(vec![]),
            ..Default::default()
        };
        assert!(checked(read(time), &p, time).unwrap().events.is_empty());
        p.calendar_keys = None;
        let mut value = read(time);
        value.authorization = "denied".into();
        let v = checked(value, &p, time).unwrap();
        assert!(v.events.is_empty() && v.calendars.is_empty());
    }
    #[test]
    fn late_reads_after_disconnect_or_selection_change_are_ignored() {
        let time = 1700000000.;
        let mut s = state(time);
        s.epoch = 2;
        s.preference.enabled = false;
        s.read = blank();
        apply_read(&mut s, 1, Ok(read(time)));
        assert!(s.read.events.is_empty());
        s.preference.enabled = true;
        apply_read(&mut s, 1, Ok(read(time)));
        assert!(s.read.events.is_empty());
        apply_read(&mut s, 2, Ok(read(time)));
        assert_eq!(s.read.events.len(), 1);
        apply_read(&mut s, 2, Err("offline".into()));
        assert!(s.read.events.is_empty());
    }
    #[test]
    fn dismiss_tracks_occurrence_time_and_does_not_suppress_a_rescheduled_event() {
        let time = 1700000000.;
        let mut s = state(time);
        let original = s.read.events[0].clone();
        s.dismissed.insert(occurrence(&original), original.end);
        assert!(snapshot(&s, time, false).reminder.is_none());
        s.read.events[0].start += 60.;
        assert!(snapshot(&s, time, false).reminder.is_some());
        s.read.events[0].all_day = true;
        assert!(snapshot(&s, time, false).reminder.is_none());
    }
    #[test]
    fn sorting_deduplication_and_absolute_instants_do_not_depend_on_local_dst() {
        let time = 1710050000.;
        let mut v = read(time);
        v.events = vec![
            event('b', time + 3600.),
            event('a', time + 60.),
            event('a', time + 60.),
            event('d', time - 7200.),
        ];
        let p = Preference::default();
        let v = checked(v, &p, time).unwrap();
        assert_eq!(
            v.events
                .iter()
                .map(|e| e.key.chars().next().unwrap())
                .collect::<Vec<_>>(),
            vec!['a', 'b']
        );
        assert_eq!(v.events[0].start, time + 60.);
    }
    #[test]
    fn malformed_native_metadata_and_unsupported_meeting_urls_are_rejected() {
        let p = Preference::default();
        let time = 1700000000.;
        for url in [
            "javascript:alert(1)",
            "http://teams.microsoft.com/meet",
            "https://teams.microsoft.com.evil.test/",
            "https://evil.test/?next=teams.microsoft.com",
            "https://user:pass@teams.microsoft.com/",
            "https://teams.microsoft.com:444/",
        ] {
            assert!(!approved_url(url));
        }
        for url in [
            "https://teams.microsoft.com/l/meetup-join/123",
            "https://acme.webex.com/meet/test",
            "https://app.slack.com/huddle/a",
        ] {
            assert!(approved_url(url));
        }
        let mut v = read(time);
        v.events[0].end = f64::NAN;
        assert!(checked(v, &p, time).is_err());
        let mut v = read(time);
        v.events[0].title = "bad\ntext".into();
        assert!(checked(v, &p, time).is_err());
    }
    #[test]
    fn timed_out_callbacks_can_arrive_without_using_a_freed_context() {
        let id = SERIAL.fetch_add(1, Ordering::Relaxed);
        let (tx, _rx) = tokio::sync::oneshot::channel();
        pending().lock().unwrap().insert(id, tx);
        {
            let _guard = Pending(id);
        }
        receive(id, std::ptr::null());
        assert!(!pending().lock().unwrap().contains_key(&id));
    }
}

fn show_reminder(app: &tauri::AppHandle, expected: Option<String>) {
    let handle = app.clone();
    let _ = app.run_on_main_thread(move || {
        if current(&handle).reminder.as_ref().map(occurrence) != expected {
            return;
        }
        if expected.is_none() {
            if let Some(window) = handle.get_webview_window("calendar-reminder") {
                let _ = window.hide();
            }
            return;
        }
        if handle.get_webview_window("main").is_some_and(|window| {
            window.is_visible().unwrap_or(false) && window.is_focused().unwrap_or(false)
        }) {
            return;
        }
        let result = (|| -> Result<(), String> {
            let window = if let Some(window) = handle.get_webview_window("calendar-reminder") {
                window
            } else {
                tauri::WebviewWindowBuilder::new(
                    &handle,
                    "calendar-reminder",
                    tauri::WebviewUrl::App("index.html".into()),
                )
                .title("여울 · 예정 회의")
                .inner_size(384., 320.)
                .min_inner_size(320., 192.)
                .decorations(false)
                .always_on_top(true)
                .skip_taskbar(true)
                .visible(false)
                .focused(false)
                .build()
                .map_err(|_| "일정 알림 창을 열지 못했습니다.")?
            };
            if let Some(monitor) = handle
                .get_webview_window("main")
                .and_then(|w| w.current_monitor().ok().flatten())
                .or_else(|| window.primary_monitor().ok().flatten())
            {
                let area = monitor.work_area();
                let margin = (16. * monitor.scale_factor()).round() as u32;
                let size = window
                    .outer_size()
                    .map_err(|_| "일정 알림 크기를 확인하지 못했습니다.")?;
                let width = size
                    .width
                    .min(area.size.width.saturating_sub(margin * 2).max(1));
                let height = size
                    .height
                    .min(area.size.height.saturating_sub(margin * 2).max(1));
                if width != size.width || height != size.height {
                    let _ = window.set_min_size(Some(tauri::PhysicalSize::new(
                        width.min(320),
                        height.min(192),
                    )));
                    let _ = window.set_size(tauri::PhysicalSize::new(width, height));
                }
                let x = i64::from(area.position.x)
                    + i64::from(area.size.width.saturating_sub(width).saturating_sub(margin));
                let y = i64::from(area.position.y)
                    + i64::from(margin.min(area.size.height.saturating_sub(height)));
                let _ = window.set_position(tauri::PhysicalPosition::new(
                    x.clamp(i32::MIN as i64, i32::MAX as i64) as i32,
                    y.clamp(i32::MIN as i64, i32::MAX as i64) as i32,
                ));
            }
            super::placement::show_passive(&window)
        })();
        if let Err(error) = result {
            let _ = handle.emit("calendar-error", error);
        }
    });
}
pub fn hide_during_meeting(app: &tauri::AppHandle) {
    if app.state::<AppState>().0.busy.load(Ordering::Acquire) {
        if let Some(state) = app.try_state::<CalendarState>() {
            state.0.lock().unwrap().last_card = None;
        }
        if let Some(window) = app.get_webview_window("calendar-reminder") {
            let _ = window.hide();
        }
    }
}
#[tauri::command]
pub fn calendar_show(app: tauri::AppHandle) -> Result<(), String> {
    super::tray::show(&app)?;
    app.emit("show-calendar", ())
        .map_err(|_| "예정 회의 화면을 열지 못했습니다.")?;
    if let Some(window) = app.get_webview_window("calendar-reminder") {
        let _ = window.hide();
    }
    Ok(())
}
