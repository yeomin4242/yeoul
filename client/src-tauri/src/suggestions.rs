//! Local mic-use suggestions. This module never starts/stops capture or a network session.
use super::*;
use std::collections::{BTreeMap, BTreeSet};
use std::time::Instant;

#[derive(Clone, Debug, Serialize, Deserialize, PartialEq, Eq, PartialOrd, Ord)]
#[serde(rename_all = "lowercase")]
pub enum MeetingApp {
    Zoom,
    Teams,
    Slack,
    Webex,
}
fn wall_now() -> f64 {
    std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .unwrap_or_default()
        .as_secs_f64()
}
fn all_apps() -> Vec<MeetingApp> {
    vec![
        MeetingApp::Zoom,
        MeetingApp::Teams,
        MeetingApp::Slack,
        MeetingApp::Webex,
    ]
}
fn default_enabled() -> bool {
    true
}
#[derive(Clone, Debug, Serialize, Deserialize, PartialEq)]
#[serde(rename_all = "camelCase")]
struct Preference {
    #[serde(default = "default_enabled")]
    enabled: bool,
    #[serde(default = "all_apps")]
    apps: Vec<MeetingApp>,
    #[serde(default)]
    snoozed_until: f64,
}
impl Default for Preference {
    fn default() -> Self {
        Self {
            enabled: true,
            apps: all_apps(),
            snoozed_until: 0.0,
        }
    }
}
#[derive(Clone, Debug, Deserialize)]
struct Observation {
    supported: bool,
    complete: bool,
    active_apps: Vec<MeetingApp>,
}
#[derive(Clone, Debug, Serialize, PartialEq)]
#[serde(rename_all = "camelCase")]
pub struct Proposal {
    id: String,
    kind: String,
    apps: Vec<MeetingApp>,
}
#[derive(Clone, Debug, Serialize, PartialEq)]
#[serde(rename_all = "camelCase")]
pub struct SuggestionSnapshot {
    enabled: bool,
    apps: Vec<MeetingApp>,
    snoozed_until: f64,
    status: String,
    suggestion: Option<Proposal>,
}
#[derive(Default)]
struct Episode {
    since: f64,
    samples: u32,
    absent_since: Option<f64>,
    handled: bool,
}
#[derive(Default)]
struct Tracker {
    episodes: BTreeMap<MeetingApp, Episode>,
    pending: Option<Proposal>,
    serial: u64,
    was_recording: bool,
    bound: BTreeSet<MeetingApp>,
    inactive_since: Option<f64>,
    end_handled: bool,
}
impl Tracker {
    fn reset(&mut self) {
        let serial = self.serial;
        *self = Self::default();
        self.serial = serial;
    }
    fn proposal(&mut self, kind: &str, apps: Vec<MeetingApp>) {
        self.serial += 1;
        self.pending = Some(Proposal {
            id: format!("suggestion-{}", self.serial),
            kind: kind.into(),
            apps,
        });
    }
    fn dismiss(&mut self) {
        self.pending = None;
        self.end_handled = true;
    }
    fn snooze(&mut self) {
        self.dismiss();
        for episode in self.episodes.values_mut() {
            episode.handled = false;
        }
    }
    fn update(
        &mut self,
        observation: &Observation,
        apps: &[MeetingApp],
        now: f64,
        recording: bool,
        ai_busy: bool,
        quiet: bool,
    ) {
        let active: BTreeSet<_> = observation
            .active_apps
            .iter()
            .filter(|app| apps.contains(app))
            .cloned()
            .collect();
        if !observation.supported || !observation.complete {
            self.inactive_since = None;
            for episode in self.episodes.values_mut() {
                episode.absent_since = None;
                episode.samples = 0;
                episode.since = now;
            }
            // Permission/device errors are never an end-of-call signal.
            self.pending = None;
            return;
        }
        for app in &active {
            let episode = self.episodes.entry(app.clone()).or_insert_with(|| Episode {
                since: now,
                ..Episode::default()
            });
            if episode.absent_since.take().is_some() {
                episode.since = now;
                episode.samples = 0;
            }
            episode.samples += 1;
            if recording {
                episode.handled = true;
                self.bound.insert(app.clone());
            }
        }
        self.episodes.retain(|app, episode| {
            if active.contains(app) {
                true
            } else {
                let start = *episode.absent_since.get_or_insert(now);
                now - start < 20.0
            }
        });
        if recording {
            if !self.was_recording {
                self.pending = None;
                self.end_handled = false;
            }
            if !active.is_empty() {
                self.inactive_since = None;
                self.end_handled = false;
                if self.pending.as_ref().is_some_and(|p| p.kind == "end") {
                    self.pending = None;
                }
            } else if !self.bound.is_empty() {
                let absent = *self.inactive_since.get_or_insert(now);
                if now - absent >= 20.0 && !self.end_handled && !quiet {
                    self.end_handled = true;
                    self.proposal("end", self.bound.iter().cloned().collect());
                }
            }
        } else {
            if self.was_recording {
                self.bound.clear();
                self.inactive_since = None;
                self.pending = None;
            }
            if self.pending.as_ref().is_some_and(|p| {
                p.kind == "start" && !p.apps.iter().any(|app| active.contains(app))
            }) {
                self.pending = None;
            }
            let eligible: Vec<_> = self
                .episodes
                .iter()
                .filter(|(app, e)| {
                    active.contains(*app) && e.samples >= 2 && now - e.since >= 3.0 && !e.handled
                })
                .map(|(app, _)| app.clone())
                .collect();
            if !eligible.is_empty() && !quiet && !ai_busy && self.pending.is_none() {
                for app in &eligible {
                    self.episodes.get_mut(app).unwrap().handled = true;
                }
                self.proposal("start", eligible);
            }
        }
        self.was_recording = recording;
        if quiet {
            self.pending = None;
        }
    }
}
struct Inner {
    preference: Preference,
    tracker: Tracker,
    snapshot: SuggestionSnapshot,
    epoch: u64,
}
pub struct SuggestionState(Mutex<Inner>);
fn snapshot(
    preference: &Preference,
    status: &str,
    pending: Option<Proposal>,
) -> SuggestionSnapshot {
    SuggestionSnapshot {
        enabled: preference.enabled,
        apps: preference.apps.clone(),
        snoozed_until: preference.snoozed_until,
        status: if preference.enabled { status } else { "off" }.into(),
        suggestion: pending,
    }
}
fn path(app: &tauri::AppHandle) -> Result<std::path::PathBuf, String> {
    Ok(app
        .path()
        .app_config_dir()
        .map_err(|_| "시작 제안 설정 경로를 찾지 못했습니다.")?
        .join("meeting-suggestions.json"))
}
fn valid(preference: &Preference) -> bool {
    preference.apps.len() <= all_apps().len()
        && (!preference.enabled || !preference.apps.is_empty())
        && preference.apps.iter().collect::<BTreeSet<_>>().len() == preference.apps.len()
        && preference.snoozed_until.is_finite()
        && preference.snoozed_until >= 0.0
}
fn persist(app: &tauri::AppHandle, preference: &Preference) -> Result<(), String> {
    let path = path(app)?;
    std::fs::create_dir_all(path.parent().unwrap())
        .map_err(|_| "시작 제안 설정을 저장하지 못했습니다.")?;
    let pending = path.with_extension("pending");
    std::fs::write(
        &pending,
        serde_json::to_vec(preference).map_err(|_| "시작 제안 설정을 읽지 못했습니다.")?,
    )
    .map_err(|_| "시작 제안 설정을 저장하지 못했습니다.")?;
    std::fs::rename(pending, path).map_err(|_| "시작 제안 설정을 저장하지 못했습니다.".into())
}
#[cfg(target_os = "macos")]
unsafe extern "C" {
    fn meeting_observe_activity(
        context: *mut std::ffi::c_void,
        callback: extern "C" fn(*mut std::ffi::c_void, *const c_char),
    );
}
fn observe() -> Observation {
    #[cfg(target_os = "macos")]
    {
        extern "C" fn receive(context: *mut std::ffi::c_void, value: *const c_char) {
            if !context.is_null() && !value.is_null() {
                unsafe {
                    let output = &mut *(context as *mut Option<Observation>);
                    *output = serde_json::from_slice(CStr::from_ptr(value).to_bytes()).ok();
                }
            }
        }
        let mut output: Option<Observation> = None;
        unsafe {
            meeting_observe_activity((&mut output as *mut Option<Observation>).cast(), receive);
        }
        output.unwrap_or(Observation {
            supported: true,
            complete: false,
            active_apps: vec![],
        })
    }
    #[cfg(not(target_os = "macos"))]
    {
        Observation {
            supported: false,
            complete: false,
            active_apps: vec![],
        }
    }
}
fn hide_card(app: &tauri::AppHandle) {
    if let Some(window) = app.get_webview_window("meeting-suggestion") {
        let _ = window.hide();
    }
}
fn show_card(app: &tauri::AppHandle, expected_id: String) {
    let handle = app.clone();
    let _ = app.run_on_main_thread(move || {
        {
            let state = handle.state::<SuggestionState>();
            let inner = state.0.lock().unwrap();
            if (!inner.snapshot.enabled
                && inner
                    .snapshot
                    .suggestion
                    .as_ref()
                    .is_none_or(|p| p.kind != "preview"))
                || inner
                    .snapshot
                    .suggestion
                    .as_ref()
                    .is_none_or(|p| p.id != expected_id)
            {
                return;
            }
        }
        let result = (|| -> Result<(), String> {
            let window = if let Some(window) = handle.get_webview_window("meeting-suggestion") {
                window
            } else {
                tauri::WebviewWindowBuilder::new(
                    &handle,
                    "meeting-suggestion",
                    tauri::WebviewUrl::App("index.html".into()),
                )
                .title("여울 · 회의 제안")
                .inner_size(396.0, 248.0)
                .min_inner_size(320.0, 220.0)
                .resizable(true)
                .decorations(false)
                .transparent(true)
                .always_on_top(true)
                .focused(false)
                .visible(false)
                .skip_taskbar(true)
                .build()
                .map_err(|_| "시작 제안 창을 열지 못했습니다.")?
            };
            let monitor = handle
                .get_webview_window("main")
                .and_then(|main| main.current_monitor().ok().flatten())
                .or_else(|| window.primary_monitor().ok().flatten());
            if let Some(monitor) = monitor {
                let area = monitor.work_area();
                let margin = (16.0 * monitor.scale_factor()).round() as u32;
                let size = window
                    .outer_size()
                    .map_err(|_| "시작 제안 창 크기를 읽지 못했습니다.")?;
                let width = size
                    .width
                    .min(area.size.width.saturating_sub(margin * 2).max(1));
                let height = size
                    .height
                    .min(area.size.height.saturating_sub(margin * 2).max(1));
                if width != size.width || height != size.height {
                    let _ = window.set_min_size(Some(tauri::PhysicalSize::new(
                        width.min((320.0 * monitor.scale_factor()) as u32),
                        height.min((240.0 * monitor.scale_factor()) as u32),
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
            let _ = handle.emit("meeting-suggestion-error", error);
        }
    });
}
fn publish(app: &tauri::AppHandle, value: &SuggestionSnapshot, old_id: Option<String>) {
    let handle = app.clone();
    let value = value.clone();
    let _ = app.run_on_main_thread(move || {
        {
            let state = handle.state::<SuggestionState>();
            if state.0.lock().unwrap().snapshot != value {
                return;
            }
        }
        let _ = handle.emit("meeting-suggestion-state", &value);
        super::tray::suggestion_changed(&handle, value.suggestion.as_ref());
        match value.suggestion.as_ref() {
            Some(proposal) if Some(proposal.id.clone()) != old_id => {
                show_card(&handle, proposal.id.clone())
            }
            None => hide_card(&handle),
            _ => {}
        }
    });
}
pub fn setup(app: &tauri::AppHandle) {
    let preference = path(app)
        .ok()
        .and_then(|path| std::fs::read(path).ok())
        .and_then(|bytes| serde_json::from_slice::<Preference>(&bytes).ok())
        .filter(valid)
        .unwrap_or_default();
    let status = if preference.enabled {
        "checking"
    } else {
        "off"
    };
    let initial = snapshot(&preference, status, None);
    app.manage(SuggestionState(Mutex::new(Inner {
        preference,
        tracker: Tracker::default(),
        snapshot: initial,
        epoch: 0,
    })));
    let handle = app.clone();
    tauri::async_runtime::spawn(async move {
        let began = Instant::now();
        loop {
            let preference = {
                let state = handle.state::<SuggestionState>();
                let inner = state.0.lock().unwrap();
                (inner.preference.clone(), inner.epoch)
            };
            if preference.0.enabled {
                let mut job = tokio::task::spawn_blocking(observe);
                let observation = match tokio::time::timeout(Duration::from_secs(3), &mut job).await
                {
                    Ok(result) => result.unwrap_or(Observation {
                        supported: true,
                        complete: false,
                        active_apps: vec![],
                    }),
                    Err(_) => {
                        // Keep waiting on this exact native call; never launch an
                        // unbounded set of overlapping probes after a timeout.
                        let state = handle.state::<SuggestionState>();
                        let changed = {
                            let mut inner = state.0.lock().unwrap();
                            if inner.epoch == preference.1 {
                                let value = snapshot(&inner.preference, "unavailable", None);
                                let old = inner.snapshot.suggestion.as_ref().map(|p| p.id.clone());
                                inner.snapshot = value.clone();
                                Some((value, old))
                            } else {
                                None
                            }
                        };
                        if let Some((value, old)) = changed {
                            publish(&handle, &value, old);
                        }
                        job.await.unwrap_or(Observation {
                            supported: true,
                            complete: false,
                            active_apps: vec![],
                        })
                    }
                };
                let app_state = handle.state::<AppState>();
                let recording = app_state.0.busy.load(Ordering::Acquire);
                let ai_busy = app_state.0.notes_busy.load(Ordering::Acquire);
                let state = handle.state::<SuggestionState>();
                let changed = {
                    let mut inner = state.0.lock().unwrap();
                    if inner.epoch != preference.1 {
                        None
                    } else {
                        let quiet = preference.0.snoozed_until > wall_now();
                        inner.tracker.update(
                            &observation,
                            &preference.0.apps,
                            began.elapsed().as_secs_f64(),
                            recording,
                            ai_busy,
                            quiet,
                        );
                        let status = if !observation.supported {
                            "unsupported"
                        } else if !observation.complete {
                            "unavailable"
                        } else if quiet {
                            "snoozed"
                        } else {
                            "ready"
                        };
                        let value =
                            snapshot(&inner.preference, status, inner.tracker.pending.clone());
                        if value == inner.snapshot {
                            None
                        } else {
                            let old = inner.snapshot.suggestion.as_ref().map(|p| p.id.clone());
                            inner.snapshot = value.clone();
                            Some((value, old))
                        }
                    }
                };
                if let Some((value, old)) = changed {
                    publish(&handle, &value, old);
                }
            }
            tokio::time::sleep(Duration::from_secs(3)).await;
        }
    });
}
#[tauri::command]
pub fn meeting_suggestion_state(state: tauri::State<SuggestionState>) -> SuggestionSnapshot {
    state.0.lock().unwrap().snapshot.clone()
}
#[tauri::command]
pub fn meeting_suggestion_configure(
    app: tauri::AppHandle,
    state: tauri::State<SuggestionState>,
    enabled: bool,
    apps: Vec<MeetingApp>,
) -> Result<SuggestionSnapshot, String> {
    let (value, old) = {
        let mut inner = state.0.lock().unwrap();
        let preference = Preference {
            enabled,
            apps,
            snoozed_until: if enabled {
                0.0
            } else {
                inner.preference.snoozed_until
            },
        };
        if !valid(&preference) {
            return Err("제안할 회의 앱을 하나 이상 선택해 주세요.".into());
        }
        persist(&app, &preference)?;
        let old = inner.snapshot.suggestion.as_ref().map(|p| p.id.clone());
        inner.preference = preference;
        inner.epoch += 1;
        inner.tracker.reset();
        let value = snapshot(
            &inner.preference,
            if enabled { "checking" } else { "off" },
            None,
        );
        inner.snapshot = value.clone();
        (value, old)
    };
    publish(&app, &value, old);
    Ok(value)
}
#[tauri::command]
pub fn meeting_suggestion_preview(
    app: tauri::AppHandle,
    state: tauri::State<SuggestionState>,
) -> Result<SuggestionSnapshot, String> {
    let value = {
        let mut inner = state.0.lock().unwrap();
        if inner
            .tracker
            .pending
            .as_ref()
            .is_some_and(|p| p.kind != "preview")
        {
            return Err("현재 표시 중인 회의 제안이 있습니다.".into());
        }
        let sample = inner
            .preference
            .apps
            .first()
            .cloned()
            .unwrap_or(MeetingApp::Zoom);
        inner.tracker.proposal("preview", vec![sample]);
        let current_status = inner.snapshot.status.clone();
        let value = snapshot(&inner.preference, &current_status, inner.tracker.pending.clone());
        inner.snapshot = value.clone();
        value
    };
    publish(&app, &value, None);
    Ok(value)
}
#[tauri::command]
pub fn meeting_suggestion_action(
    app: tauri::AppHandle,
    state: tauri::State<SuggestionState>,
    id: String,
    action: String,
) -> Result<SuggestionSnapshot, String> {
    if action == "start" || action == "stop" {
        let expected_kind = if action == "start" { "start" } else { "end" };
        let (value, old, apps) = {
            let mut inner = state.0.lock().unwrap();
            let Some(proposal) = inner.tracker.pending.as_ref() else {
                return Err("이 제안은 더 이상 유효하지 않습니다.".into());
            };
            if proposal.id != id || proposal.kind != expected_kind {
                return Err("이 제안은 더 이상 유효하지 않습니다.".into());
            }
            let apps = proposal.apps.clone();
            inner.tracker.dismiss();
            let value = snapshot(
                &inner.preference,
                if inner.preference.snoozed_until > wall_now() {
                    "snoozed"
                } else {
                    "ready"
                },
                None,
            );
            inner.snapshot = value.clone();
            (value, Some(id), apps)
        };
        super::tray::show(&app)?;
        hide_card(&app);
        let event_name = if action == "start" {
            "meeting-suggestion-start"
        } else {
            "meeting-suggestion-stop"
        };
        let _ = app.emit_to("main", event_name, json!({ "apps": apps }));
        publish(&app, &value, old);
        return Ok(value);
    }
    if action == "open" {
        let value = state.0.lock().unwrap().snapshot.clone();
        if value
            .suggestion
            .as_ref()
            .is_none_or(|proposal| proposal.id != id)
        {
            return Err("이 제안은 더 이상 유효하지 않습니다.".into());
        }
        super::tray::show(&app)?;
        let _ = app.emit_to(
            "main",
            "show-meeting-suggestion",
            json!({"kind":value.suggestion.as_ref().map(|p|p.kind.clone())}),
        );
        hide_card(&app);
        if value
            .suggestion
            .as_ref()
            .is_some_and(|p| p.kind == "preview")
        {
            let cleared = {
                let mut inner = state.0.lock().unwrap();
                if inner.tracker.pending.as_ref().is_some_and(|p| p.id == id) {
                    inner.tracker.dismiss();
                    inner.snapshot.suggestion = None;
                }
                inner.snapshot.clone()
            };
            publish(&app, &cleared, Some(id));
            return Ok(cleared);
        }
        return Ok(value);
    }
    let (value, old) = {
        let mut inner = state.0.lock().unwrap();
        if inner
            .tracker
            .pending
            .as_ref()
            .is_none_or(|proposal| proposal.id != id)
        {
            return Err("이 제안은 더 이상 유효하지 않습니다.".into());
        }
        let old = Some(id);
        match action.as_str() {
            "dismiss" => inner.tracker.dismiss(),
            "snooze" => {
                let mut next = inner.preference.clone();
                next.snoozed_until = wall_now() + 900.0;
                persist(&app, &next)?;
                inner.preference = next;
                inner.epoch += 1;
                inner.tracker.snooze();
            }
            _ => return Err("제안 동작을 확인해 주세요.".into()),
        }
        let value = snapshot(
            &inner.preference,
            if inner.preference.snoozed_until > wall_now() {
                "snoozed"
            } else {
                "ready"
            },
            None,
        );
        inner.snapshot = value.clone();
        (value, old)
    };
    publish(&app, &value, old);
    Ok(value)
}
pub fn open_pending(app: &tauri::AppHandle) -> Result<(), String> {
    let state = app.state::<SuggestionState>();
    let id = state
        .0
        .lock()
        .unwrap()
        .snapshot
        .suggestion
        .as_ref()
        .map(|p| p.id.clone())
        .ok_or("현재 제안이 없습니다.")?;
    meeting_suggestion_action(app.clone(), state, id, "open".into()).map(|_| ())
}
pub fn close_card(app: &tauri::AppHandle) {
    let state = app.state::<SuggestionState>();
    let id = state
        .0
        .lock()
        .unwrap()
        .snapshot
        .suggestion
        .as_ref()
        .map(|p| p.id.clone());
    if let Some(id) = id {
        let _ = meeting_suggestion_action(app.clone(), state, id, "dismiss".into());
    }
    hide_card(app);
}

#[cfg(test)]
mod tests {
    use super::*;
    fn signal(apps: Vec<MeetingApp>) -> Observation {
        Observation {
            supported: true,
            complete: true,
            active_apps: apps,
        }
    }
    fn tick(tracker: &mut Tracker, apps: Vec<MeetingApp>, time: f64, recording: bool) {
        tracker.update(&signal(apps), &all_apps(), time, recording, false, false);
    }
    #[test]
    fn input_must_be_stable_and_running_apps_or_output_only_never_suggest() {
        let mut t = Tracker::default();
        tick(&mut t, vec![], 0.0, false);
        tick(&mut t, vec![], 6.0, false);
        assert!(t.pending.is_none());
        tick(&mut t, vec![MeetingApp::Teams], 7.0, false);
        assert!(t.pending.is_none());
        tick(&mut t, vec![MeetingApp::Teams], 8.0, false);
        assert!(t.pending.is_none());
        tick(&mut t, vec![MeetingApp::Teams], 10.0, false);
        assert_eq!(t.pending.as_ref().unwrap().kind, "start");
        assert_eq!(t.pending.as_ref().unwrap().apps, vec![MeetingApp::Teams]);
    }
    #[test]
    fn dismissed_usage_does_not_repeat_until_a_genuine_inactive_gap() {
        let mut t = Tracker::default();
        tick(&mut t, vec![MeetingApp::Teams], 0.0, false);
        tick(&mut t, vec![MeetingApp::Teams], 3.0, false);
        let first = t.pending.clone().unwrap();
        t.dismiss();
        tick(&mut t, vec![MeetingApp::Teams], 300.0, false);
        assert!(t.pending.is_none());
        tick(&mut t, vec![], 301.0, false);
        tick(&mut t, vec![MeetingApp::Teams], 310.0, false);
        tick(&mut t, vec![MeetingApp::Teams], 314.0, false);
        assert!(t.pending.is_none());
        tick(&mut t, vec![], 315.0, false);
        tick(&mut t, vec![], 336.0, false);
        tick(&mut t, vec![MeetingApp::Teams], 340.0, false);
        tick(&mut t, vec![MeetingApp::Teams], 343.0, false);
        assert_ne!(t.pending.as_ref().unwrap().id, first.id);
    }
    #[test]
    fn manual_start_and_manual_end_do_not_reprompt_for_the_same_mic_use() {
        let mut t = Tracker::default();
        tick(&mut t, vec![MeetingApp::Slack], 0.0, true);
        tick(&mut t, vec![MeetingApp::Slack], 3.0, true);
        assert!(t.pending.is_none());
        tick(&mut t, vec![MeetingApp::Slack], 10.0, false);
        tick(&mut t, vec![MeetingApp::Slack], 13.0, false);
        assert!(t.pending.is_none());
        assert!(t.bound.is_empty());
    }
    #[test]
    fn end_is_a_suggestion_after_twenty_healthy_inactive_seconds_and_errors_reset_it() {
        let mut t = Tracker::default();
        tick(&mut t, vec![MeetingApp::Webex], 0.0, true);
        tick(&mut t, vec![], 3.0, true);
        tick(&mut t, vec![], 22.0, true);
        assert!(t.pending.is_none());
        t.update(
            &Observation {
                supported: true,
                complete: false,
                active_apps: vec![],
            },
            &all_apps(),
            23.0,
            true,
            false,
            false,
        );
        tick(&mut t, vec![], 40.0, true);
        tick(&mut t, vec![], 59.0, true);
        assert!(t.pending.is_none());
        tick(&mut t, vec![], 60.0, true);
        assert_eq!(t.pending.as_ref().unwrap().kind, "end");
        t.dismiss();
        tick(&mut t, vec![], 100.0, true);
        assert!(t.pending.is_none());
        tick(&mut t, vec![MeetingApp::Webex], 101.0, true);
        tick(&mut t, vec![], 104.0, true);
        tick(&mut t, vec![], 124.0, true);
        assert_eq!(t.pending.as_ref().unwrap().kind, "end");
    }
    #[test]
    fn unknown_observation_clears_stale_cards_but_does_not_create_an_end() {
        let mut t = Tracker::default();
        tick(&mut t, vec![MeetingApp::Teams], 0.0, false);
        tick(&mut t, vec![MeetingApp::Teams], 3.0, false);
        assert!(t.pending.is_some());
        t.update(
            &Observation {
                supported: true,
                complete: false,
                active_apps: vec![],
            },
            &all_apps(),
            10.0,
            false,
            false,
            false,
        );
        assert!(t.pending.is_none());
        assert!(!t.episodes.is_empty());
    }
    #[test]
    fn ai_busy_and_snooze_defer_prompts_and_per_app_opt_out_excludes_inputs() {
        let mut t = Tracker::default();
        t.update(
            &signal(vec![MeetingApp::Teams]),
            &[MeetingApp::Slack],
            0.0,
            false,
            false,
            false,
        );
        t.update(
            &signal(vec![MeetingApp::Teams]),
            &[MeetingApp::Slack],
            4.0,
            false,
            false,
            false,
        );
        assert!(t.pending.is_none());
        assert!(t.episodes.is_empty());
        t.update(
            &signal(vec![MeetingApp::Slack]),
            &all_apps(),
            5.0,
            false,
            true,
            false,
        );
        t.update(
            &signal(vec![MeetingApp::Slack]),
            &all_apps(),
            8.0,
            false,
            true,
            false,
        );
        assert!(t.pending.is_none());
        t.update(
            &signal(vec![MeetingApp::Slack]),
            &all_apps(),
            9.0,
            false,
            false,
            false,
        );
        assert!(t.pending.is_some());
        t.snooze();
        t.update(
            &signal(vec![MeetingApp::Slack]),
            &all_apps(),
            800.0,
            false,
            false,
            true,
        );
        assert!(t.pending.is_none());
        t.update(
            &signal(vec![MeetingApp::Slack]),
            &all_apps(),
            910.0,
            false,
            false,
            false,
        );
        assert!(t.pending.is_some());
    }
    #[test]
    fn a_different_supported_app_can_prompt_while_an_earlier_episode_was_dismissed() {
        let mut t = Tracker::default();
        tick(&mut t, vec![MeetingApp::Teams], 0.0, false);
        tick(&mut t, vec![MeetingApp::Teams], 3.0, false);
        t.dismiss();
        tick(
            &mut t,
            vec![MeetingApp::Teams, MeetingApp::Slack],
            4.0,
            false,
        );
        tick(
            &mut t,
            vec![MeetingApp::Teams, MeetingApp::Slack],
            7.0,
            false,
        );
        assert_eq!(t.pending.as_ref().unwrap().apps, vec![MeetingApp::Slack]);
    }
    #[test]
    fn disabled_detection_stays_off_after_preview_dismissal_or_snooze() {
        let preference = Preference {
            enabled: false,
            ..Preference::default()
        };
        for status in ["ready", "checking", "snoozed", "unavailable"] {
            let value = snapshot(&preference, status, None);
            assert!(!value.enabled);
            assert_eq!(value.status, "off");
            assert!(value.suggestion.is_none());
        }
    }
    #[test]
    fn opt_in_preferences_are_separate_validate_inputs_and_preserve_old_tokens() {
        let value: Preference = serde_json::from_str("{}").unwrap();
        assert!(value.enabled);
        assert_eq!(value.apps, all_apps());
        assert!(value.apps.contains(&MeetingApp::Zoom));
        assert!(valid(&value));
        assert!(!valid(&Preference {
            enabled: true,
            apps: vec![],
            snoozed_until: 0.0
        }));
        assert!(!valid(&Preference {
            enabled: true,
            apps: vec![MeetingApp::Slack, MeetingApp::Slack],
            snoozed_until: 0.0
        }));
        assert!(
            serde_json::from_str::<Preference>(r#"{"enabled":true,"apps":["unknown"]}"#).is_err()
        );
        let mut t = Tracker::default();
        tick(&mut t, vec![MeetingApp::Zoom], 0.0, false);
        tick(&mut t, vec![MeetingApp::Zoom], 3.0, false);
        let id = t.pending.clone().unwrap().id;
        assert_eq!(t.pending.as_ref().unwrap().apps, vec![MeetingApp::Zoom]);
        t.reset();
        assert!(t.pending.is_none());
        tick(&mut t, vec![MeetingApp::Teams], 10.0, false);
        tick(&mut t, vec![MeetingApp::Teams], 13.0, false);
        assert_ne!(t.pending.unwrap().id, id);
    }
    #[test]
    fn actual_native_metadata_probe_is_bounded_and_only_returns_allowlisted_app_ids() {
        let value = observe();
        assert!(value.active_apps.iter().all(|app| all_apps().contains(app)));
        assert!(value.active_apps.len() <= all_apps().len());
        if cfg!(target_os = "macos") {
            assert!(value.supported);
        }
    }
}
