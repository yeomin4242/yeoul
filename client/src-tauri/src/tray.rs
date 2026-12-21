//! Background access never reads settings credentials or starts a session.
use super::*;
use tauri::{
    menu::{IsMenuItem, Menu, MenuId, MenuItem, PredefinedMenuItem},
    tray::TrayIconBuilder,
};
pub struct TrayState {
    menu: Menu<tauri::Wry>,
    controls_separator: PredefinedMenuItem<tauri::Wry>,
    library: MenuItem<tauri::Wry>,
    pause: MenuItem<tauri::Wry>,
    end: MenuItem<tauri::Wry>,
    status: MenuItem<tauri::Wry>,
    suggestion: MenuItem<tauri::Wry>,
    calendar: MenuItem<tauri::Wry>,
    previous: Mutex<(String, bool)>,
}
fn report(app: &tauri::AppHandle, error: String) {
    let state = app.state::<AppState>();
    let value = {
        let mut snapshot = state.0.snapshot.lock().unwrap();
        snapshot.message = error.clone();
        snapshot.clone()
    };
    let _ = app.emit("client-state", &value);
    let _ = app.emit("client-control-error", error);
    let _ = show(app);
}
pub fn show(app: &tauri::AppHandle) -> Result<(), String> {
    let window = app
        .get_webview_window("main")
        .ok_or("자막 창을 찾지 못했습니다.")?;
    placement::reveal(&window)
}
#[tauri::command]
pub fn hide_main_window(window: tauri::WebviewWindow) -> Result<(), String> {
    window.hide().map_err(|_| "창을 숨기지 못했습니다.".into())
}
// Reuse ExitRequested so active capture is drained by the existing coordinator.
#[tauri::command]
pub fn quit_app(app: tauri::AppHandle) {
    app.exit(0);
}
pub fn setup(app: &tauri::AppHandle) -> tauri::Result<()> {
    let status = MenuItem::with_id(app, "status", "대기 중", false, None::<&str>)?;
    let show = MenuItem::with_id(app, "show", "자막 창 열기", true, None::<&str>)?;
    let hide = MenuItem::with_id(app, "hide", "창 숨기기", true, None::<&str>)?;
    let pause = MenuItem::with_id(app, "pause", "일시 정지", false, None::<&str>)?;
    let end = MenuItem::with_id(app, "end", "회의 종료", false, None::<&str>)?;
    let library = MenuItem::with_id(app, "library", "회의록 보관함", true, None::<&str>)?;
    let quit = MenuItem::with_id(app, "quit", "종료", true, None::<&str>)?;
    let suggestion = MenuItem::with_id(app, "suggestion", "회의 제안 확인", true, None::<&str>)?;
    let calendar = MenuItem::with_id(app, "calendar", "예정 회의", true, None::<&str>)?;
    let settings = MenuItem::with_id(app, "settings", "설정", true, None::<&str>)?;
    let status_separator = PredefinedMenuItem::separator(app)?;
    let window_separator = PredefinedMenuItem::separator(app)?;
    let controls_separator = PredefinedMenuItem::separator(app)?;
    let quit_separator = PredefinedMenuItem::separator(app)?;
    let menu = Menu::with_items(
        app,
        &[
            &status,
            &status_separator,
            &show,
            &hide,
            &window_separator,
            &library,
            &calendar,
            &settings,
            &quit_separator,
            &quit,
        ],
    )?;
    TrayIconBuilder::with_id("yeoul")
        .icon_templated(tauri::image::Image::from_bytes(include_bytes!(
            "../icons/tray-template@2x.png"
        ))?)
        .tooltip("여울 · 대기 중")
        .menu(&menu)
        .on_menu_event(|app, event| {
            let result = match event.id.as_ref() {
                "show" => self::show(app),
                "suggestion" => super::suggestions::open_pending(app),
                "hide" => app
                    .get_webview_window("main")
                    .ok_or("자막 창을 찾지 못했습니다.".into())
                    .and_then(hide_main_window),
                "settings" => self::show(app)
                    .and_then(|_| app.emit("show-settings", ()).map_err(|e| e.to_string())),
                "calendar" => super::calendar::calendar_show(app.clone()),
                "library" => self::show(app)
                    .and_then(|_| app.emit("show-library", ()).map_err(|e| e.to_string())),
                "pause" => {
                    let state = app.state::<AppState>();
                    let paused = {
                        let snapshot = state.0.snapshot.lock().unwrap();
                        snapshot.paused || snapshot.phase == "paused"
                    };
                    request_control(app, &state, Control::Pause(!paused))
                }
                "end" => request_control(app, &app.state::<AppState>(), Control::Stop),
                "quit" => {
                    quit_app(app.clone());
                    Ok(())
                }
                _ => Ok(()),
            };
            if let Err(error) = result {
                report(app, error);
            }
        })
        .build(app)?;
    app.manage(TrayState {
        menu,
        controls_separator,
        library,
        pause,
        end,
        status,
        suggestion,
        calendar,
        previous: Mutex::new((String::new(), false)),
    });
    Ok(())
}
/// Insert/remove only the affected items; stable groups keep their native order.
fn item_presence(
    menu: &Menu<tauri::Wry>,
    item: &dyn IsMenuItem<tauri::Wry>,
    visible: bool,
    before: &MenuId,
) -> tauri::Result<()> {
    let items = menu.items()?;
    let present = items.iter().any(|entry| entry.id() == item.id());
    match (present, visible) {
        (true, false) => menu.remove(item),
        (false, true) => {
            let index = items
                .iter()
                .position(|entry| entry.id() == before)
                .unwrap_or(items.len());
            menu.insert(item, index)
        }
        _ => Ok(()),
    }
}

#[derive(Debug, PartialEq)]
struct Presentation {
    status: &'static str,
    pause: Option<&'static str>,
    end: bool,
}
fn presentation(phase: &str, paused: bool) -> Presentation {
    let status = match phase {
        "live" if paused => "일시 정지",
        "live" => "자막 진행 중",
        "paused" => "일시 정지",
        "finishing" => "종료·저장 중",
        "error" => "연결 확인 필요",
        "idle" => "대기 중",
        "reconnecting" => "재연결 중",
        _ => "연결 중",
    };
    let active = !["idle", "error", "finishing"].contains(&phase);
    Presentation {
        status,
        pause: active.then_some(if paused || phase == "paused" {
            "다시 시작"
        } else {
            "일시 정지"
        }),
        end: active,
    }
}

pub fn update(app: &tauri::AppHandle, value: &Value) {
    super::calendar::hide_during_meeting(app);
    let phase = value["phase"].as_str().unwrap_or("idle").to_owned();
    let paused = value["paused"] == true;
    let handle = app.clone();
    // Serialize native menu mutations on the UI thread, also used by proposal changes.
    let _ = app.run_on_main_thread(move || {
        let Some(state) = handle.try_state::<TrayState>() else {
            return;
        };
        let mut previous = state.previous.lock().unwrap();
        if previous.0 == phase && previous.1 == paused {
            return;
        }
        let view = presentation(&phase, paused);
        let result = (|| -> tauri::Result<()> {
            item_presence(
                &state.menu,
                &state.controls_separator,
                view.end,
                state.library.id(),
            )?;
            item_presence(
                &state.menu,
                &state.end,
                view.end,
                state.controls_separator.id(),
            )?;
            item_presence(
                &state.menu,
                &state.pause,
                view.pause.is_some(),
                state.end.id(),
            )?;
            if let Some(label) = view.pause {
                state.pause.set_text(label)?;
            }
            state.pause.set_enabled(view.pause.is_some())?;
            state.end.set_enabled(view.end)?;
            state.status.set_text(view.status)?;
            Ok(())
        })();
        if result.is_ok() {
            *previous = (phase, paused);
        }
        if let Some(icon) = handle.tray_by_id("yeoul") {
            let _ = icon.set_tooltip(Some(format!("여울 · {}", view.status)));
        }
    });
}
pub fn quit_error(app: &tauri::AppHandle, error: String) {
    report(app, error);
}

pub fn suggestion_changed(app: &tauri::AppHandle, value: Option<&super::suggestions::Proposal>) {
    let visible = value.is_some();
    let handle = app.clone();
    let _ = app.run_on_main_thread(move || {
        if let Some(state) = handle.try_state::<TrayState>() {
            let _ = item_presence(&state.menu, &state.suggestion, visible, state.calendar.id());
        }
    });
}

pub fn calendar_changed(app: &tauri::AppHandle, _event: Option<&super::calendar::Event>) {
    // Event details stay in the calendar view; the menu entry has a stable, short name.
    if let Some(state) = app.try_state::<TrayState>() {
        let _ = state.calendar.set_text("예정 회의");
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn idle_error_and_finishing_have_no_active_meeting_actions() {
        for phase in ["idle", "error", "finishing"] {
            let view = presentation(phase, false);
            assert!(!view.end);
            assert!(view.pause.is_none());
        }
    }
    #[test]
    fn pause_remains_available_during_connection_and_recovery() {
        assert_eq!(presentation("live", false).pause, Some("일시 정지"));
        assert_eq!(presentation("paused", true).pause, Some("다시 시작"));
        assert_eq!(presentation("paused", false).pause, Some("다시 시작"));
        assert_eq!(presentation("live", true).status, "일시 정지");
        for phase in ["connecting", "loading", "reconnecting"] {
            let view = presentation(phase, false);
            assert!(view.end);
            assert_eq!(view.pause, Some("일시 정지"));
            assert_eq!(presentation(phase, true).pause, Some("다시 시작"));
        }
    }
}
