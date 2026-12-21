//! Transactional OS registration; a shortcut never starts a meeting.
use super::*;
use std::{collections::HashSet,str::FromStr};
use tauri_plugin_global_shortcut::{GlobalShortcutExt,Shortcut,ShortcutState};
#[derive(Clone,Debug,Default,Deserialize,Serialize)]
#[serde(default)]
pub struct Bindings { pub show:String, pub pause:String, pub bookmark:String }
#[derive(Default)]
pub struct ShortcutSettings { value:Mutex<Bindings>,pressed:Mutex<HashSet<u32>> }
fn entries(value:&Bindings)->Result<Vec<(Shortcut,&'static str)>,String>{
 let mut seen=HashSet::new();let mut result=Vec::new();
 for (text,action) in [(&value.show,"show"),(&value.pause,"pause"),(&value.bookmark,"bookmark")] {
  let text=text.trim();if text.is_empty(){continue;}
  if text.len()>100{return Err("단축키는 100자 이내로 입력해 주세요.".into());}
  let shortcut=Shortcut::from_str(text).map_err(|_|"단축키 형식을 확인해 주세요. 예: CommandOrControl+Shift+J".to_owned())?;
  if !shortcut.mods.intersects(tauri_plugin_global_shortcut::Modifiers::SUPER|tauri_plugin_global_shortcut::Modifiers::CONTROL|tauri_plugin_global_shortcut::Modifiers::ALT){return Err("Command·Control·Option·Shift 중 조합 키를 포함해 주세요.".into());}
  if !seen.insert(shortcut.id()){return Err("서로 다른 동작에 같은 단축키를 지정할 수 없습니다.".into());}
  result.push((shortcut,action));
 }
 Ok(result)
}
fn path(app:&tauri::AppHandle)->Result<std::path::PathBuf,String>{Ok(app.path().app_config_dir().map_err(|_|"단축키 설정 경로를 찾지 못했습니다.")?.join("shortcuts.json"))}
#[tauri::command]
pub fn shortcut_settings(state:tauri::State<ShortcutSettings>)->Bindings{state.value.lock().unwrap().clone()}
trait Registrar {fn register(&self,shortcut:Shortcut)->Result<(),String>;fn unregister(&self,shortcut:Shortcut)->Result<(),String>;}
struct NativeRegistrar<'a>(&'a tauri::AppHandle);
impl Registrar for NativeRegistrar<'_>{
 fn register(&self,shortcut:Shortcut)->Result<(),String>{self.0.global_shortcut().register(shortcut).map_err(|e|e.to_string())}
 fn unregister(&self,shortcut:Shortcut)->Result<(),String>{self.0.global_shortcut().unregister(shortcut).map_err(|e|e.to_string())}
}
fn persist(path:&std::path::Path,value:&Bindings)->Result<(),String>{std::fs::create_dir_all(path.parent().unwrap()).map_err(|_|"단축키 설정을 저장하지 못했습니다.")?;let temp=path.with_extension("tmp");std::fs::write(&temp,serde_json::to_vec(value).unwrap()).map_err(|_|"단축키 설정을 저장하지 못했습니다.")?;std::fs::rename(temp,path).map_err(|_|"단축키 설정을 저장하지 못했습니다.".into())}
fn transaction(current:&mut Bindings,value:Bindings,registrar:&impl Registrar,save:impl FnOnce(&Bindings)->Result<(),String>)->Result<Bindings,String>{
 let next=entries(&value)?;let old=entries(current)?;let old_ids:HashSet<_>=old.iter().map(|(s,_)|s.id()).collect();let next_ids:HashSet<_>=next.iter().map(|(s,_)|s.id()).collect();let mut added=Vec::new();
 for (shortcut,_) in &next{if !old_ids.contains(&shortcut.id()){if registrar.register(*shortcut).is_err(){for s in added{let _=registrar.unregister(s);}return Err("다른 앱에서 사용 중이거나 등록할 수 없는 단축키입니다. 이전 단축키는 유지됩니다.".into());}added.push(*shortcut);}}
 if let Err(error)=save(&value){for s in added{let _=registrar.unregister(s);}return Err(error);}
 for (shortcut,_) in old{if !next_ids.contains(&shortcut.id()){let _=registrar.unregister(shortcut);}}
 *current=value.clone();Ok(value)
}
#[tauri::command]
pub fn configure_shortcuts(app:tauri::AppHandle,state:tauri::State<ShortcutSettings>,value:Bindings)->Result<Bindings,String>{
 let mut current=state.value.lock().unwrap();let saved=transaction(&mut current,value,&NativeRegistrar(&app),|value|persist(&path(&app)?,value))?;settings_pressed_reset(&state);Ok(saved)
}

fn settings_pressed_reset(state:&ShortcutSettings){state.pressed.lock().unwrap().clear();}
pub fn setup(app:&tauri::AppHandle){
 app.manage(ShortcutSettings::default());
 let saved=path(app).ok().and_then(|p|std::fs::read(p).ok()).and_then(|b|serde_json::from_slice::<Bindings>(&b).ok()).unwrap_or_default();
 if let Err(error)=configure_shortcuts(app.clone(),app.state(),saved){let _=app.emit("client-control-error",error);}
}
pub fn handle(app:&tauri::AppHandle,shortcut:&Shortcut,event:tauri_plugin_global_shortcut::ShortcutEvent){
 let Some(settings)=app.try_state::<ShortcutSettings>()else{return;};
 if event.state()==ShortcutState::Released{settings.pressed.lock().unwrap().remove(&shortcut.id());return;}
 if !settings.pressed.lock().unwrap().insert(shortcut.id()){return;}
 let Ok(value)=settings.value.try_lock()else{return;};let action=entries(&value).ok().and_then(|v|v.into_iter().find(|(s,_)|s.id()==shortcut.id()).map(|(_,a)|a));drop(value);
 let result=match action {
  Some("show")=>tray::show(app),
  Some("pause")=>{let state=app.state::<AppState>();let paused=state.0.snapshot.lock().unwrap().paused;request_control(app,&state,Control::Pause(!paused))},
  Some("bookmark")=>{let state=app.state::<AppState>();let snapshot=state.0.snapshot.lock().unwrap();if !matches!(snapshot.phase.as_str(),"live"|"paused")||snapshot.session_id.is_none(){Err("현재 연결된 회의에서만 중요 표시를 할 수 있습니다.".into())}else{app.emit("shortcut-bookmark",snapshot.session_id.clone()).map_err(|_|"중요 표시 동작을 전달하지 못했습니다.".into())}},
  _=>Ok(())
 };
 if let Err(error)=result{let _=app.emit("client-control-error",error);}
}
#[cfg(test)]mod tests{use super::*;#[test]fn parses_and_rejects_duplicate_and_unmodified(){assert!(entries(&Bindings{show:"CommandOrControl+Shift+J".into(),..Default::default()}).is_ok());assert!(entries(&Bindings{show:"J".into(),..Default::default()}).is_err());assert!(entries(&Bindings{show:"Ctrl+K".into(),pause:"Control+K".into(),..Default::default()}).is_err());assert!(entries(&Bindings{show:"Invalid+Keystroke".into(),..Default::default()}).is_err());assert!(entries(&Bindings::default()).unwrap().is_empty());assert!(entries(&Bindings{show:"Shift+J".into(),..Default::default()}).is_err());let state=ShortcutSettings::default();state.pressed.lock().unwrap().insert(123);settings_pressed_reset(&state);assert!(state.pressed.lock().unwrap().is_empty());}}

#[cfg(test)]mod transaction_tests{
 use super::*;use std::cell::RefCell;
 struct FakeRegistrar{registered:RefCell<HashSet<u32>>,fail:Option<u32>,removed:RefCell<Vec<u32>>}
 impl Registrar for FakeRegistrar{
  fn register(&self,s:Shortcut)->Result<(),String>{if self.fail==Some(s.id()){return Err("OS conflict".into());}assert!(self.registered.borrow_mut().insert(s.id()));Ok(())}
  fn unregister(&self,s:Shortcut)->Result<(),String>{self.registered.borrow_mut().remove(&s.id());self.removed.borrow_mut().push(s.id());Ok(())}
 }
 #[test]fn production_transaction_rolls_back_later_registration_and_persistence_failures(){
  let dir=std::env::temp_dir().join(format!("yeoul-shortcut-{}",std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).unwrap().as_nanos()));std::fs::create_dir(&dir).unwrap();let path=dir.join("shortcuts.json");
  let old=Bindings{show:"Ctrl+J".into(),..Default::default()};persist(&path,&old).unwrap();let previous=std::fs::read(&path).unwrap();let old_ids:HashSet<_>=entries(&old).unwrap().into_iter().map(|(s,_)|s.id()).collect();
  let next=Bindings{show:"Ctrl+K".into(),pause:"Ctrl+P".into(),..Default::default()};let staged=entries(&next).unwrap();let mut current=old.clone();
  let registrar=FakeRegistrar{registered:RefCell::new(old_ids.clone()),fail:Some(staged[1].0.id()),removed:RefCell::new(vec![])};
  assert!(transaction(&mut current,next.clone(),&registrar,|v|persist(&path,v)).is_err());assert_eq!(*registrar.registered.borrow(),old_ids);assert_eq!(registrar.removed.borrow().as_slice(),&[staged[0].0.id()]);assert_eq!(current.show,old.show);assert!(current.pause.is_empty());assert_eq!(std::fs::read(&path).unwrap(),previous);
  let registrar=FakeRegistrar{registered:RefCell::new(old_ids.clone()),fail:None,removed:RefCell::new(vec![])};std::fs::create_dir(path.with_extension("tmp")).unwrap();
  assert!(transaction(&mut current,next,&registrar,|v|persist(&path,v)).is_err());assert_eq!(*registrar.registered.borrow(),old_ids);assert_eq!(registrar.removed.borrow().len(),2);assert_eq!(current.show,old.show);assert!(current.pause.is_empty());assert_eq!(std::fs::read(&path).unwrap(),previous);std::fs::remove_dir_all(dir).unwrap();
 }
}
