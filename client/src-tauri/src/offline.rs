//! Opt-in offline PCM spool. Independent bounded worker; ciphertext only on disk.
use super::*;
use aes_gcm::{Aes256Gcm, Key, KeyInit, Nonce, aead::{Aead, Generate}};
use std::{path::{Path,PathBuf},sync::{mpsc as channel,atomic::AtomicU64},io::Write};
const MAX_BYTES:u64=64*1024*1024;
const MAX_SAMPLES:u64=16000*30*60;
const EXPIRY:f64=24.*60.*60.;
const SEGMENT:usize=15*16000*2;
#[derive(Clone,Deserialize,Serialize)]
struct Envelope {meeting_id:String,segment_id:String,endpoint:String,source:String,language:String,target_language:String,fallback_language:Option<String>,created_at:f64,transcript_revision:u64,pcm16:String}
#[derive(Clone)]
struct Ingress {tx:channel::SyncSender<(usize,Vec<u8>)>,offline:Arc<AtomicBool>,sources:Arc<[AtomicBool;2]>,failed:Arc<AtomicBool>}
static ACTIVE:AtomicBool=AtomicBool::new(false);
static INGRESS:OnceLock<Mutex<Option<Ingress>>>=OnceLock::new();
fn now()->f64{std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).unwrap_or_default().as_secs_f64()}
fn folder(app:&tauri::AppHandle)->Result<PathBuf,String>{Ok(app.path().app_local_data_dir().map_err(|_|"로컬 복구 경로를 찾지 못했습니다.")?.join("offline-audio"))}
fn key(create:bool)->Result<Vec<u8>,String>{
 let entry=keyring::Entry::new("dev.local.yeoul-captions","offline-audio-v1").map_err(|_|"복구 암호화 키에 접근하지 못했습니다.")?;
 let value=match entry.get_password(){Ok(v)=>v,Err(keyring::Error::NoEntry) if create=>{let key=Key::<Aes256Gcm>::generate();let value=base64::engine::general_purpose::STANDARD.encode(key);entry.set_password(&value).map_err(|_|"복구 암호화 키를 키체인에 저장하지 못했습니다.")?;value},Err(_)=>return Err("복구 암호화 키를 키체인에서 읽지 못했습니다. 음성은 복구할 수 없으며 폐기할 수 있습니다.".into())};
 let bytes=base64::engine::general_purpose::STANDARD.decode(value).map_err(|_|"복구 암호화 키 형식이 다릅니다.")?;if bytes.len()!=32{return Err("복구 암호화 키 형식이 다릅니다.".into());}Ok(bytes)
}
fn encrypt(key:&[u8],value:&Envelope)->Result<Vec<u8>,String>{let cipher=Aes256Gcm::new_from_slice(key).map_err(|_|"복구 암호화 키 형식이 다릅니다.")?;let nonce=Nonce::generate();let plain=serde_json::to_vec(value).map_err(|_|"복구 구간을 만들지 못했습니다.")?;let sealed=cipher.encrypt(&nonce,plain.as_slice()).map_err(|_|"복구 음성을 암호화하지 못했습니다.")?;let mut bytes=b"YEOULO1".to_vec();bytes.extend_from_slice(&nonce);bytes.extend(sealed);Ok(bytes)}
fn decrypt(key:&[u8],bytes:&[u8])->Result<Envelope,String>{if bytes.len()<35||bytes.len()>2*1024*1024||&bytes[..7]!=b"YEOULO1"{return Err("암호화 복구 구간 형식이 다릅니다.".into());}let cipher=Aes256Gcm::new_from_slice(key).map_err(|_|"복구 키 형식이 다릅니다.")?;let nonce=Nonce::try_from(&bytes[7..19]).map_err(|_|"암호화 복구 구간 형식이 다릅니다.")?;let plain=cipher.decrypt(&nonce,&bytes[19..]).map_err(|_|"복구 음성의 암호화 검증에 실패했습니다.".to_owned())?;serde_json::from_slice(&plain).map_err(|_|"복구 구간 내용을 읽지 못했습니다.".into())}
fn files(dir:&Path)->Result<Vec<PathBuf>,String>{if !dir.exists(){return Ok(vec![]);}let mut values=Vec::new();for e in std::fs::read_dir(dir).map_err(|_|"복구 폴더를 열지 못했습니다.")?{let e=e.map_err(|_|"복구 폴더를 읽지 못했습니다.")?;if e.file_type().map_err(|_|"복구 파일을 확인하지 못했습니다.")?.is_file()&&e.path().extension().is_some_and(|x|x=="sealed"||x=="tmp"){values.push(e.path());}}values.sort();Ok(values)}
fn read(key:&[u8],path:&Path)->Result<Envelope,String>{let size=path.metadata().map_err(|_|"복구 파일을 찾지 못했습니다.")?.len();if size>2*1024*1024{return Err("복구 구간이 너무 큽니다.".into());}decrypt(key,&std::fs::read(path).map_err(|_|"복구 파일을 읽지 못했습니다.")?)}
fn cleanup(dir:&Path,key:&[u8])->Result<usize,String>{cleanup_files(dir,Some(key))}
fn cleanup_files(dir:&Path,key:Option<&[u8]>)->Result<usize,String>{
 if let Some(key)=key{for path in files(dir)?{if path.extension().is_some_and(|x|x=="tmp"){if let Ok(value)=read(key,&path){if path.file_stem().and_then(|s|s.to_str())==Some(value.segment_id.as_str()){let target=path.with_extension("sealed");if !target.exists(){std::fs::rename(&path,target).map_err(|_|"암호화 임시 구간을 복원하지 못했습니다.")?;}}}}}}
 let mut expired=0;for p in files(dir)?{let modified=p.metadata().ok().and_then(|m|m.modified().ok()).and_then(|t|t.duration_since(std::time::UNIX_EPOCH).ok()).map(|t|t.as_secs_f64());let recorded=key.and_then(|k|read(k,&p).ok()).map(|v|v.created_at);let oldest=recorded.into_iter().chain(modified).fold(f64::INFINITY,f64::min);if now()-oldest>EXPIRY{std::fs::remove_file(p).map_err(|_|"만료된 복구 음성을 지우지 못했습니다.")?;expired+=1;}}Ok(expired)
}
pub fn setup(app:&tauri::AppHandle){let app=app.clone();tauri::async_runtime::spawn(async move{loop{let owned=app.clone();let _=tokio::task::spawn_blocking(move||{if let Ok(dir)=folder(&owned){if files(&dir).map(|f|!f.is_empty()).unwrap_or(false){let key=key(false).ok();if let Ok(expired)=cleanup_files(&dir,key.as_deref()){if expired>0{let _=owned.emit("client-control-error",format!("24시간이 지난 로컬 복구 구간 {expired}개를 폐기했습니다."));let _=owned.emit("offline-recovery-changed",());}}}}}).await;tokio::time::sleep(Duration::from_secs(60)).await;}});}

fn write_segment(dir:&Path,key:&[u8],value:&Envelope)->Result<(),String>{
 let bytes=encrypt(key,value)?;let used=files(dir)?.into_iter().try_fold(0u64,|sum,p|p.metadata().map(|m|sum+m.len())).map_err(|_|"복구 용량을 확인하지 못했습니다.")?;
 if used+bytes.len() as u64>MAX_BYTES{return Err("로컬 복구 한도 64MiB에 도달해 복구 저장을 중단했습니다. 자막은 계속 표시됩니다.".into());}
 let path=dir.join(format!("{}.sealed",value.segment_id));let temp=path.with_extension("tmp");
 let result=(||->std::io::Result<()>{let mut options=std::fs::OpenOptions::new();options.write(true).create_new(true);#[cfg(unix)]{use std::os::unix::fs::OpenOptionsExt;options.mode(0o600);}let mut file=options.open(&temp)?;file.write_all(&bytes)?;file.sync_all()?;std::fs::rename(&temp,&path)?;Ok(())})();
 if result.is_err(){let _=std::fs::remove_file(temp);return Err("디스크에 암호화 음성을 저장하지 못해 복구 저장을 중단했습니다. 자막은 계속 표시됩니다.".into());}Ok(())
}
pub struct Capture {ingress:Ingress,stop:Arc<AtomicBool>,revision:Arc<AtomicU64>,confirmed:AtomicBool,finished:Arc<AtomicBool>,installed:bool}
impl Capture {
 pub async fn create(app:&SessionRuntime,settings:&Settings,meeting:&str)->Option<Self>{
  if !settings.offline_recovery||!settings.save_transcript{return None;}
  #[cfg(test)]
  if let Some(factory)=&app.offline_factory{return Some(factory(settings,meeting));}
  if ACTIVE.load(Ordering::Acquire){let _=app.emit("client-control-error","이전 회의의 로컬 복구 저장을 마무리 중입니다. 이번 회의에는 복구 저장을 시작하지 못했습니다.");return None;}let handle=app.app.clone()?;let settings=settings.clone();let meeting=meeting.to_owned();
  let prepared=tokio::task::spawn_blocking(move||{let dir=folder(&handle)?;std::fs::create_dir_all(&dir).map_err(|_|"복구 폴더를 만들지 못했습니다.")?;#[cfg(unix)]{use std::os::unix::fs::PermissionsExt;std::fs::set_permissions(&dir,std::fs::Permissions::from_mode(0o700)).map_err(|_|"복구 폴더 권한을 설정하지 못했습니다.")?;}let key=key(true)?;let expired=cleanup(&dir,&key)?;Ok::<_,String>((handle,dir,key,settings,meeting,expired))}).await;
  let (handle,dir,key,settings,meeting,expired)=match prepared{Ok(Ok(v))=>v,_=>{let _=app.emit("client-control-error","로컬 복구를 준비하지 못했습니다. 암호화 음성은 저장되지 않으며 자막은 계속 표시됩니다.");return None;}};
  if expired>0{let _=handle.emit("client-control-error",format!("24시간이 지난 로컬 복구 구간 {expired}개를 폐기했습니다."));}
  let emit=Arc::new(move|name:&str,value:Value|{let _=handle.emit(name,value);});
  Some(Self::worker(dir,key,settings,meeting,emit,true))
 }
 fn worker(dir:PathBuf,key:Vec<u8>,settings:Settings,meeting:String,emit:Arc<dyn Fn(&str,Value)+Send+Sync>,installed:bool)->Self{
  let(tx,rx)=channel::sync_channel::<(usize,Vec<u8>)>(40);let ingress=Ingress{tx,offline:Arc::new(AtomicBool::new(false)),sources:Arc::new([AtomicBool::new(settings.mic_enabled),AtomicBool::new(settings.system_enabled)]),failed:Arc::new(AtomicBool::new(false))};let worker=ingress.clone();let stop=Arc::new(AtomicBool::new(false));let worker_stop=stop.clone();let revision=Arc::new(AtomicU64::new(0));let worker_revision=revision.clone();
  if installed{ACTIVE.store(true,Ordering::Release);}
  let finished=Arc::new(AtomicBool::new(false));let worker_finished=finished.clone();
  std::thread::spawn(move||{
   let mut buffers=[Vec::new(),Vec::new()];let mut total=0u64;
   let flush=|source:usize,buffer:&mut Vec<u8>|->Result<(),String>{if buffer.is_empty(){return Ok(());}let nonce=aes_gcm::aead::Nonce::<Aes256Gcm>::generate();let id=format!("{}-{}",(now()*1000000.) as u64,nonce.iter().map(|b|format!("{b:02x}")).collect::<String>());let target=settings.translation_language.clone().unwrap_or_else(||settings.languages[0].clone());let fallback=settings.fallback_language.clone().or_else(||settings.languages.iter().find(|l|**l!=target).cloned());let value=Envelope{meeting_id:meeting.clone(),segment_id:id,endpoint:settings.endpoint.clone(),source:if source==0{"mic"}else{"system"}.into(),language:if source==0{settings.mic_language.clone()}else{settings.system_language.clone()},target_language:target,fallback_language:fallback,created_at:now(),transcript_revision:worker_revision.load(Ordering::Acquire),pcm16:base64::engine::general_purpose::STANDARD.encode(&*buffer)};write_segment(&dir,&key,&value)?;buffer.clear();Ok(())};
   let mut failure_reported=false;
   loop {
    let incoming=rx.recv_timeout(Duration::from_millis(200));
    let empty=incoming.is_err();
    if worker.failed.load(Ordering::Acquire)&&!failure_reported{failure_reported=true;let _=emit("client-control-error",json!("로컬 복구 대기열 한도에 도달해 복구 저장을 중단했습니다. 자막은 계속 표시됩니다."));}
    let operation=(||->Result<(),String>{if worker.failed.load(Ordering::Acquire){buffers.iter_mut().for_each(Vec::clear);return Ok(());}if let Ok((source,bytes))=incoming{total+=bytes.len() as u64/2;if total>MAX_SAMPLES{return Err("로컬 복구 음성이 합계 30분에 도달해 저장을 중단했습니다. 자막은 계속 표시됩니다.".into());}buffers[source].extend(bytes);if buffers[source].len()>=SEGMENT{flush(source,&mut buffers[source])?;}}
      if !worker.offline.load(Ordering::Acquire)||worker_stop.load(Ordering::Acquire){for source in 0..2{flush(source,&mut buffers[source])?;}}Ok(())})();
    if let Err(error)=operation{worker.failed.store(true,Ordering::Release);let _=emit("client-control-error",json!(error));}
    if worker_stop.load(Ordering::Acquire)&&empty{break;}
   }
   if installed{ACTIVE.store(false,Ordering::Release);}
   worker_finished.store(true,Ordering::Release);
   emit("offline-recovery-changed",json!(null));
  });
  if installed{*INGRESS.get_or_init(||Mutex::new(None)).lock().unwrap()=Some(ingress.clone());}Self{ingress,stop,revision,confirmed:AtomicBool::new(false),finished,installed}
 }
 #[cfg(test)]
 pub(super) fn fixture(dir:PathBuf,settings:Settings,meeting:String,emit:Arc<dyn Fn(&str,Value)+Send+Sync>)->Self{Self::worker(dir,vec![7u8;32],settings,meeting,emit,true)}
 pub async fn finish(&self){self.ingress.offline.store(false,Ordering::Release);self.stop.store(true,Ordering::Release);while !self.finished.load(Ordering::Acquire){tokio::time::sleep(Duration::from_millis(10)).await;}}
 pub fn confirm(&self,revision:u64){if !self.confirmed.load(Ordering::Acquire){self.revision.store(revision,Ordering::Release);self.confirmed.store(true,Ordering::Release);}}
 pub fn offline(&self,enabled:bool,settings:&Settings){self.ingress.sources[0].store(settings.mic_enabled,Ordering::Release);self.ingress.sources[1].store(settings.system_enabled,Ordering::Release);self.ingress.offline.store(enabled&&self.confirmed.load(Ordering::Acquire)&&!self.ingress.failed.load(Ordering::Acquire),Ordering::Release);}
 pub fn enabled(&self)->bool{self.ingress.offline.load(Ordering::Acquire)}
}
impl Drop for Capture{fn drop(&mut self){self.ingress.offline.store(false,Ordering::Release);self.stop.store(true,Ordering::Release);if self.installed{*INGRESS.get_or_init(||Mutex::new(None)).lock().unwrap()=None;}}}
pub fn consent(stop:bool,sources:(Option<bool>,Option<bool>)){
 if let Some(ingress)=INGRESS.get_or_init(||Mutex::new(None)).lock().unwrap().as_ref(){if stop{ingress.offline.store(false,Ordering::Release);}for (index,enabled) in [sources.0,sources.1].iter().enumerate(){if *enabled==Some(false){ingress.sources[index].store(false,Ordering::Release);}}}
}
fn offer_to(ingress:&Ingress,source:usize,bytes:&[u8]){
 if ingress.offline.load(Ordering::Acquire)&&ingress.sources[source].load(Ordering::Acquire)&&!ingress.failed.load(Ordering::Acquire){if ingress.tx.try_send((source,bytes.to_vec())).is_err(){ingress.failed.store(true,Ordering::Release);}}
}
pub fn offer(source:usize,bytes:&[u8]){
 if let Some(ingress)=INGRESS.get_or_init(||Mutex::new(None)).lock().unwrap().as_ref(){offer_to(ingress,source,bytes);}
}

#[tauri::command]
pub async fn offline_recovery_list(app:tauri::AppHandle)->Result<Value,String>{if ACTIVE.load(Ordering::Acquire){return Err("로컬 복구 저장을 마무리한 뒤 목록을 새로 불러와 주세요.".into());}tokio::task::spawn_blocking(move||{let dir=folder(&app)?;let paths=files(&dir)?;if paths.is_empty(){return Ok(json!({"items":[],"expired":0,"unreadable":0}));}let key=key(false)?;let expired=cleanup(&dir,&key)?;let mut items=Vec::new();let mut unreadable=0;for p in files(&dir)?{match read(&key,&p){Ok(v)=>items.push(json!({"meeting_id":v.meeting_id,"segment_id":v.segment_id,"source":v.source,"created_at":v.created_at,"duration_s":v.pcm16.len() as f64*0.75/32000.})),Err(_)=>unreadable+=1}}Ok(json!({"items":items,"expired":expired,"unreadable":unreadable}))}).await.map_err(|_|"복구 목록을 읽지 못했습니다.".to_owned())?}
#[tauri::command]
pub async fn offline_recovery_action(app:tauri::AppHandle,state:tauri::State<'_,AppState>,segment_id:String,discard:bool)->Result<Value,String>{
 if ACTIVE.load(Ordering::Acquire)||state.0.busy.load(Ordering::Acquire)||state.0.notes_busy.swap(true,Ordering::AcqRel){return Err("회의와 AI 작업을 끝낸 뒤 복구 음성을 처리해 주세요.".into());}
 let _guard=super::library::NotesGuard(Some(state.inner().clone()));
 if segment_id.is_empty()||segment_id.len()>128||!segment_id.bytes().all(|b|b.is_ascii_alphanumeric()||b==b'-'||b==b'_'){return Err("복구 구간을 확인해 주세요.".into());}
 let dir=folder(&app)?;let path=dir.join(format!("{segment_id}.sealed"));
 if discard{std::fs::remove_file(path).map_err(|_|"복구 구간을 폐기하지 못했습니다.")?;return Ok(json!({"discarded":true}));}
 let owned=path.clone();let value=tokio::task::spawn_blocking(move||read(&key(false)?,&owned)).await.map_err(|_|"복구 음성을 열지 못했습니다.".to_owned())??;
 if value.segment_id!=segment_id{return Err("복구 구간 식별자가 다릅니다.".into());}
 if now()-value.created_at>EXPIRY{let _=std::fs::remove_file(path);return Err("24시간이 지난 복구 음성을 폐기했습니다.".into());}
 if state.0.settings.lock().unwrap().endpoint!=value.endpoint{return Err("이 음성을 저장한 서버로 연결 설정을 되돌린 뒤 복구해 주세요.".into());}
 let token=tokio::task::spawn_blocking(||credential()?.get_password().map_err(|_|"서버 토큰을 키체인에서 읽지 못했습니다.".to_owned())).await.map_err(|_|"키체인에 접근하지 못했습니다.".to_owned())??;
 recover_and_remove(&path,value,&token).await
}
// Keep receipt handling shared by native recovery and the opt-in real-model test.
// A failed or lost receipt must leave ciphertext available for an idempotent retry.
async fn recover_and_remove(path:&Path,value:Envelope,token:&str)->Result<Value,String>{
 let request=json!({"op":"recover_audio","meeting_id":value.meeting_id,"segment_id":value.segment_id,"transcript_revision":value.transcript_revision,"source":value.source,"language":value.language,"target_language":value.target_language,"fallback_language":value.fallback_language,"pcm16":value.pcm16});
 let result=library::request_with_token(&value.endpoint,token,request).await?;
 std::fs::remove_file(path).map_err(|_|"복구 전사는 저장됐지만 로컬 음성을 지우지 못했습니다. 다시 시도하면 중복 저장하지 않습니다.".to_owned())?;Ok(result)
}

#[tauri::command]
pub fn offline_recovery_discard_all(app:tauri::AppHandle,state:tauri::State<AppState>)->Result<(),String>{if ACTIVE.load(Ordering::Acquire)||state.0.busy.load(Ordering::Acquire)||state.0.notes_busy.load(Ordering::Acquire){return Err("회의와 AI 작업을 끝낸 뒤 폐기해 주세요.".into());}for p in files(&folder(&app)?)?{std::fs::remove_file(p).map_err(|_|"복구 음성을 폐기하지 못했습니다.")?;}Ok(())}
#[cfg(test)]mod tests{use super::*;
 fn envelope()->Envelope{Envelope{meeting_id:"meeting".into(),segment_id:"segment".into(),endpoint:"ws://127.0.0.1/ws".into(),source:"mic".into(),language:"ko".into(),target_language:"en".into(),fallback_language:Some("ko".into()),created_at:now(),transcript_revision:0,pcm16:"private-pcm-fixture".into()}}
 #[tokio::test]
 async fn worker_consent_offline_resume_and_final_drain_preserve_only_allowed_pcm(){
  let dir=std::env::temp_dir().join(format!("yeoul-lifecycle-{}",std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).unwrap().as_nanos()));std::fs::create_dir(&dir).unwrap();
  let settings=Settings{offline_recovery:true,..Default::default()};let notices=Arc::new(Mutex::new(Vec::new()));let observed=notices.clone();
  let capture=Capture::worker(dir.clone(),vec![7u8;32],settings.clone(),"meeting".into(),Arc::new(move|name,value|observed.lock().unwrap().push((name.to_owned(),value))),false);
  // Before server storage confirmation, even an offline request admits no PCM.
  capture.offline(true,&settings);offer_to(&capture.ingress,0,&[1,1,1,1]);assert!(!capture.enabled());
  capture.confirm(3);capture.offline(true,&settings);offer_to(&capture.ingress,0,&[2,2,2,2]);
  // Pause closes the ingress before an in-flight native callback can enqueue.
  capture.offline(false,&settings);offer_to(&capture.ingress,0,&[3,3,3,3]);
  let only_system=Settings{mic_enabled:false,..settings.clone()};capture.offline(true,&only_system);offer_to(&capture.ingress,0,&[4,4,4,4]);offer_to(&capture.ingress,1,&[5,5,5,5]);
  // Reconnect returns to current live audio: it admits no spool packet or replay.
  capture.offline(false,&only_system);offer_to(&capture.ingress,1,&[6,6,6,6]);
  // A later acknowledgement cannot reauthorize older buffered PCM after erasure.
  capture.confirm(4);
  // Explicit finish drains every accepted queued sample before publishing ready.
  capture.finish().await;assert!(capture.finished.load(Ordering::Acquire));
  let mut seen=Vec::new();for path in files(&dir).unwrap(){let value=read(&[7u8;32],&path).unwrap();assert_eq!(value.transcript_revision,3);seen.extend(base64::engine::general_purpose::STANDARD.decode(value.pcm16).unwrap());}
  seen.sort();assert_eq!(seen,vec![2,2,2,2,5,5,5,5]);assert_eq!(notices.lock().unwrap().last().unwrap().0,"offline-recovery-changed");drop(capture);std::fs::remove_dir_all(dir).unwrap();
 }
 #[tokio::test]
 async fn opt_out_and_unsaved_meetings_never_initialize_spool(){
  let runtime=SessionRuntime{events:Arc::new(|_,_|{}),native:Arc::new(MacCapture),timing:Timing::default(),app:None,screens:None,offline_factory:None};
  assert!(Capture::create(&runtime,&Settings::default(),"off").await.is_none());
  assert!(Capture::create(&runtime,&Settings{offline_recovery:true,save_transcript:false,..Default::default()},"unsaved").await.is_none());
 }
 #[test]
 fn restart_recovers_authenticated_temp_and_expires_unreadable_ciphertext(){
  let dir=std::env::temp_dir().join(format!("yeoul-temp-{}",std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).unwrap().as_nanos()));std::fs::create_dir(&dir).unwrap();let value=envelope();let temp=dir.join("segment.tmp");std::fs::write(&temp,encrypt(&[7u8;32],&value).unwrap()).unwrap();
  assert_eq!(files(&dir).unwrap().len(),1);cleanup(&dir,&[7u8;32]).unwrap();assert!(!temp.exists());assert_eq!(read(&[7u8;32],&dir.join("segment.sealed")).unwrap().segment_id,"segment");
  let corrupt=dir.join("interrupted.tmp");std::fs::write(&corrupt,b"YEOULO1ciphertext-fragment").unwrap();std::fs::File::open(&corrupt).unwrap().set_modified(std::time::SystemTime::now()-Duration::from_secs(EXPIRY as u64+60)).unwrap();assert_eq!(cleanup_files(&dir,None).unwrap(),1);assert!(!corrupt.exists());std::fs::remove_dir_all(dir).unwrap();
 }
 #[test]fn authenticated_ciphertext_rejects_tampering_and_wrong_key(){let key=[7u8;32];let value=envelope();let mut bytes=encrypt(&key,&value).unwrap();assert!(!bytes.windows(7).any(|w|w==b"private"));assert_eq!(decrypt(&key,&bytes).unwrap().pcm16,value.pcm16);assert!(decrypt(&[8u8;32],&bytes).is_err());let end=bytes.len()-1;bytes[end]^=1;assert!(decrypt(&key,&bytes).is_err());}
 #[test]fn expiry_and_disk_bound(){let dir=std::env::temp_dir().join(format!("yeoul-offline-{}",std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).unwrap().as_nanos()));std::fs::create_dir(&dir).unwrap();let mut value=envelope();value.created_at=now()-EXPIRY-1.;write_segment(&dir,&[7u8;32],&value).unwrap();assert_eq!(cleanup(&dir,&[7u8;32]).unwrap(),1);assert!(files(&dir).unwrap().is_empty());let cap=dir.join("full.sealed");let file=std::fs::File::create(cap).unwrap();file.set_len(MAX_BYTES).unwrap();assert!(write_segment(&dir,&[7u8;32],&envelope()).is_err());std::fs::remove_dir_all(dir).unwrap();}
}

#[cfg(test)]
pub(super) fn fixture_markers(dir:&Path)->Vec<(String,Vec<u8>,u64)>{files(dir).unwrap().iter().map(|p|{let value=read(&[7u8;32],p).unwrap();(value.source,base64::engine::general_purpose::STANDARD.decode(value.pcm16).unwrap(),value.transcript_revision)}).collect()}

#[cfg(test)]
#[path="offline_streaming_tests.rs"]
mod streaming_tests;
