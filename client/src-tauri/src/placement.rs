//! Window anchoring is independent of meeting/network settings and Keychain.
use serde::{Deserialize, Serialize};
use std::sync::{Mutex,atomic::{AtomicU64,Ordering}};
use tauri::{Manager, PhysicalPosition, PhysicalSize, WebviewWindow};

#[derive(Clone, Copy, Debug, Default, Deserialize, Serialize, PartialEq)]
#[serde(rename_all = "lowercase")]
pub enum Anchor {
    #[default]
    Right,
    Left,
    Top,
    Bottom,
}
#[derive(Clone, Debug, Default, Deserialize, Serialize)]
pub struct Placement {
    pub anchor: Anchor,
    #[serde(default)]
    pub configured: bool,
    #[serde(default)]
    pub geometry: Vec<Geometry>,
    #[serde(default)]
    pub last_monitor: Option<String>,
}
#[derive(Clone,Debug,Deserialize,Serialize)]
pub struct Geometry { monitor:String, x:f64, y:f64, width:f64, height:f64 }
pub struct PlacementState(pub Mutex<Placement>);
static SAVE_EPOCH:AtomicU64=AtomicU64::new(0);
fn save(app:&tauri::AppHandle,value:&Placement)->Result<(),String>{
 let path=path(app)?;std::fs::create_dir_all(path.parent().unwrap()).map_err(|_|"창 위치 설정 폴더를 만들지 못했습니다.")?;
 let temp=path.with_extension("tmp");std::fs::write(&temp,serde_json::to_vec(value).unwrap()).map_err(|_|"창 위치를 저장하지 못했습니다.")?;
 std::fs::rename(temp,path).map_err(|_|"창 위치를 저장하지 못했습니다.".to_owned())
}
fn monitor_key(monitor:&tauri::Monitor)->String {let scale=monitor.scale_factor();format!("{}:{:.0}x{:.0}@{:.0},{:.0}",monitor.name().map(String::as_str).unwrap_or("display"),monitor.size().width as f64/scale,monitor.size().height as f64/scale,monitor.position().x as f64/scale,monitor.position().y as f64/scale)}
fn clamped(g:&Geometry,area:(f64,f64))->(f64,f64,f64,f64){
 let w=if g.width.is_finite(){g.width.clamp(440_f64.min(area.0).max(1.),area.0.max(1.))}else{480_f64.min(area.0)};
 let h=if g.height.is_finite(){g.height.clamp(420_f64.min(area.1).max(1.),area.1.max(1.))}else{720_f64.min(area.1)};
 let x=if g.x.is_finite(){g.x.clamp(0.,(area.0-w).max(0.))}else{0.};let y=if g.y.is_finite(){g.y.clamp(0.,(area.1-h).max(0.))}else{0.};(x,y,w,h)
}
pub fn restore(window:&WebviewWindow,preference:&Placement)->Result<(),String>{
 let monitors=window.available_monitors().map_err(|_|"화면 정보를 찾지 못했습니다.")?;
 let monitor=monitors.iter().find(|m|Some(monitor_key(m))==preference.last_monitor).cloned().or_else(||window.primary_monitor().ok().flatten()).or_else(||monitors.first().cloned()).ok_or("화면 정보를 찾지 못했습니다.")?;
 let key=monitor_key(&monitor);
 let saved=preference.geometry.iter().find(|g|g.monitor==key).or_else(||preference.geometry.iter().find(|g|Some(&g.monitor)==preference.last_monitor.as_ref()));
 let Some(g)=saved else{return apply(window,preference.anchor);};let scale=monitor.scale_factor();let work=monitor.work_area();let (x,y,w,h)=clamped(g,(work.size.width as f64/scale,work.size.height as f64/scale));
 window.set_min_size(Some(PhysicalSize::new((440.*scale).min(work.size.width as f64) as u32,(420.*scale).min(work.size.height as f64) as u32))).map_err(|_|"최소 창 크기를 조정하지 못했습니다.")?;
 window.set_size(PhysicalSize::new((w*scale).round() as u32,(h*scale).round() as u32)).map_err(|_|"창 크기를 복원하지 못했습니다.")?;
 window.set_position(PhysicalPosition::new(work.position.x+(x*scale).round() as i32,work.position.y+(y*scale).round() as i32)).map_err(|_|"창 위치를 복원하지 못했습니다.".into())
}
fn visible(window:&WebviewWindow)->bool {
 let Ok(p)=window.outer_position()else{return true;};let Ok(s)=window.outer_size()else{return true;};
 window.available_monitors().unwrap_or_default().iter().any(|m|{let w=m.work_area();i64::from(p.x)<i64::from(w.position.x)+i64::from(w.size.width)&&i64::from(p.x)+i64::from(s.width)>i64::from(w.position.x)&&i64::from(p.y)<i64::from(w.position.y)+i64::from(w.size.height)&&i64::from(p.y)+48>i64::from(w.position.y)})
}
fn capture(window:&WebviewWindow)->Result<(),String>{
 if window.is_minimized().unwrap_or(false)||window.is_fullscreen().unwrap_or(false){return Ok(());}
 let app=window.app_handle();let state=app.state::<PlacementState>();let mut value=state.0.lock().unwrap();
 let monitor=window.current_monitor().ok().flatten().ok_or("화면 정보를 찾지 못했습니다.")?;let key=monitor_key(&monitor);let work=monitor.work_area();let scale=monitor.scale_factor();let p=window.outer_position().map_err(|_|"창 위치를 확인하지 못했습니다.")?;let s=window.outer_size().map_err(|_|"창 크기를 확인하지 못했습니다.")?;
 let g=Geometry{monitor:key.clone(),x:(p.x-work.position.x) as f64/scale,y:(p.y-work.position.y) as f64/scale,width:s.width as f64/scale,height:s.height as f64/scale};
 let mut next=value.clone();next.geometry.retain(|g|g.monitor!=key);next.geometry.push(g);if next.geometry.len()>16{next.geometry.remove(0);}next.last_monitor=Some(key);save(app,&next)?;*value=next;Ok(())
}
pub fn install(window:&WebviewWindow){
 let owned=window.clone();window.on_window_event(move|event|{
  if matches!(event,tauri::WindowEvent::ScaleFactorChanged{..}|tauri::WindowEvent::Focused(true))&&!visible(&owned){let value=owned.app_handle().state::<PlacementState>().0.lock().unwrap().clone();let _=restore(&owned,&value);}
  if matches!(event,tauri::WindowEvent::Moved(_)|tauri::WindowEvent::Resized(_)){
   let sequence=SAVE_EPOCH.fetch_add(1,Ordering::AcqRel)+1;let app=owned.app_handle().clone();let window=owned.clone();tauri::async_runtime::spawn(async move{tokio::time::sleep(std::time::Duration::from_millis(400)).await;if SAVE_EPOCH.load(Ordering::Acquire)==sequence{let _=app.run_on_main_thread(move||{if let Err(error)=capture(&window){use tauri::Emitter;let _=window.emit("client-control-error",error);}});}});
  }
 });
}

fn path(app: &tauri::AppHandle) -> Result<std::path::PathBuf, String> {
    Ok(app
        .path()
        .app_config_dir()
        .map_err(|_| "창 위치 설정 경로를 찾지 못했습니다.")?
        .join("window-placement.json"))
}
pub fn load(app: &tauri::AppHandle) -> Placement {
    path(app)
        .ok()
        .and_then(|p| std::fs::read(p).ok())
        .and_then(|value| serde_json::from_slice(&value).ok())
        .unwrap_or_default()
}

fn anchored_position(
    anchor: Anchor,
    origin: (i32, i32),
    area: (u32, u32),
    size: (u32, u32),
    scale: f64,
) -> (i32, i32) {
    let margin = (16.0 * scale.max(0.1)).round() as i64;
    let gap_x = i64::from(area.0).saturating_sub(i64::from(size.0)).max(0);
    let gap_y = i64::from(area.1).saturating_sub(i64::from(size.1)).max(0);
    let x = match anchor {
        Anchor::Left => margin.min(gap_x / 2),
        Anchor::Right => gap_x - margin.min(gap_x / 2),
        _ => gap_x / 2,
    };
    let y = match anchor {
        Anchor::Top => margin.min(gap_y / 2),
        Anchor::Bottom => gap_y - margin.min(gap_y / 2),
        _ => gap_y / 2,
    };
    (
        (i64::from(origin.0) + x).clamp(i32::MIN as i64, i32::MAX as i64) as i32,
        (i64::from(origin.1) + y).clamp(i32::MIN as i64, i32::MAX as i64) as i32,
    )
}

pub fn apply(window: &WebviewWindow, anchor: Anchor) -> Result<(), String> {
    let monitor = window
        .current_monitor()
        .ok()
        .flatten()
        .or_else(|| window.primary_monitor().ok().flatten())
        .ok_or("화면 정보를 찾지 못했습니다.")?;
    let work = monitor.work_area();
    let size = window
        .outer_size()
        .map_err(|_| "창 크기를 확인하지 못했습니다.")?;
    let scale = monitor.scale_factor();
    // Respect menu bar/Dock and fit after switching to a smaller display.
    let margin = (32.0 * scale).round() as u32;
    let fit = PhysicalSize::new(
        size.width
            .min(work.size.width.saturating_sub(margin).max(1)),
        size.height
            .min(work.size.height.saturating_sub(margin).max(1)),
    );
    if fit != size {
        window
            .set_min_size(Some(PhysicalSize::new(
                ((440.0 * scale).round() as u32).min(work.size.width.saturating_sub(margin).max(1)),
                ((420.0 * scale).round() as u32)
                    .min(work.size.height.saturating_sub(margin).max(1)),
            )))
            .map_err(|_| "화면에 맞게 최소 창 크기를 조정하지 못했습니다.")?;
        window
            .set_size(fit)
            .map_err(|_| "화면에 맞게 창 크기를 조정하지 못했습니다.")?;
    }
    let point = anchored_position(
        anchor,
        (work.position.x, work.position.y),
        (work.size.width, work.size.height),
        (fit.width, fit.height),
        scale,
    );
    window
        .set_position(PhysicalPosition::new(point.0, point.1))
        .map_err(|_| "창 위치를 이동하지 못했습니다.".into())
}

#[tauri::command]
pub fn load_window_placement(state: tauri::State<PlacementState>) -> Placement {
    state.0.lock().unwrap().clone()
}
#[tauri::command]
pub fn show_main_window(window: WebviewWindow) -> Result<(), String> {
    reveal(&window)
}
pub fn reveal(window: &WebviewWindow) -> Result<(), String> {
    if !visible(window){let state=window.app_handle().state::<PlacementState>();let value=state.0.lock().unwrap().clone();restore(window,&value)?;}
    window
        .unminimize()
        .map_err(|_| "창을 복원하지 못했습니다.")?;
    window
        .show()
        .map_err(|_| "자막 창을 표시하지 못했습니다.")?;
    window
        .set_focus()
        .map_err(|_| "자막 창에 초점을 맞추지 못했습니다.".into())
}
#[tauri::command]
pub fn set_window_placement(
    window: WebviewWindow,
    app: tauri::AppHandle,
    state: tauri::State<PlacementState>,
    anchor: Anchor,
) -> Result<Placement, String> {
    let previous = state.0.lock().unwrap().clone();
    apply(&window, anchor)?;
    let value = Placement { anchor, configured: true, ..previous.clone() };
    let save = || -> Result<(), String> {
        let path = path(&app)?;
        std::fs::create_dir_all(path.parent().unwrap())
            .map_err(|_| "창 위치 설정 폴더를 만들지 못했습니다.")?;
        let temp = path.with_extension("tmp");
        std::fs::write(&temp, serde_json::to_vec(&value).unwrap())
            .map_err(|_| "창 위치를 저장하지 못했습니다.")?;
        std::fs::rename(temp, path).map_err(|_| "창 위치를 저장하지 못했습니다.".to_owned())
    };
    if let Err(error) = save() {
        let _ = apply(&window, previous.anchor);
        return Err(error);
    }
    *state.0.lock().unwrap() = value.clone();
    let _=capture(&window);
    Ok(state.0.lock().unwrap().clone())
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn geometry_clamps_monitor_edges_and_scale_independent_bounds(){
      let g=Geometry{monitor:"missing".into(),x:-100.,y:3000.,width:2000.,height:900.};assert_eq!(clamped(&g,(800.,600.)),(0.,0.,800.,600.));
      let g=Geometry{monitor:"retina".into(),x:40.,y:70.,width:480.,height:720.};assert_eq!(clamped(&g,(1440.,900.)),(40.,70.,480.,720.));
      let mut g=g;g.x=f64::NAN;assert_eq!(clamped(&g,(1440.,900.)).0,0.);
    }
    #[test]
    fn defaults_and_legacy_preferences_are_right() {
        assert_eq!(Placement::default().anchor, Anchor::Right);
        assert!(!Placement::default().configured);
        let p: Placement = serde_json::from_str("{\"anchor\":\"left\"}").unwrap();
        assert_eq!(p.anchor, Anchor::Left);
        assert!(!p.configured);
        assert!(serde_json::from_str::<Placement>("{\"anchor\":\"unknown\"}").is_err());
    }
    #[test]
    fn anchors_use_work_area_and_retina_logical_margin() {
        let origin = (0, 50);
        let area = (2880, 1750);
        let size = (960, 1440);
        assert_eq!(
            anchored_position(Anchor::Right, origin, area, size, 2.0),
            (1888, 205)
        );
        assert_eq!(
            anchored_position(Anchor::Left, origin, area, size, 2.0),
            (32, 205)
        );
        assert_eq!(
            anchored_position(Anchor::Top, origin, area, size, 2.0),
            (960, 82)
        );
        assert_eq!(
            anchored_position(Anchor::Bottom, origin, area, size, 2.0),
            (960, 328)
        );
    }
    #[test]
    fn negative_monitor_coordinates_and_oversized_window_stay_in_area() {
        assert_eq!(
            anchored_position(Anchor::Right, (-1920, 24), (1920, 1056), (480, 760), 1.0),
            (-496, 172)
        );
        assert_eq!(
            anchored_position(Anchor::Bottom, (-800, -600), (640, 480), (760, 800), 1.0),
            (-800, -600)
        );
    }
}

/// Must be called on the app's main thread. macOS runtime show() makes a window
/// key; a passive toast instead orders forward without changing input focus.
pub fn show_passive(window:&tauri::WebviewWindow)->Result<(),String>{
 #[cfg(target_os="macos")]{unsafe extern "C"{fn meeting_window_show_passive(window:*mut std::ffi::c_void)->i32;}let pointer=window.ns_window().map_err(|_|"알림 창을 찾지 못했습니다.")?;if unsafe{meeting_window_show_passive(pointer)}==1{Ok(())}else{Err("알림 창을 표시하지 못했습니다.".into())}}
 #[cfg(not(target_os="macos"))]{window.show().map_err(|_|"알림 창을 표시하지 못했습니다.".into())}
}
