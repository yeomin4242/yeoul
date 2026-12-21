//! Explicit real-model test: public PCM enters the same callback as Swift capture.
//! Hardware and Keychain are intentionally excluded; all other recovery code is real.
use super::*;
use sha2::{Digest,Sha256};

#[derive(Default)]
struct PublicCapture { active:AtomicBool }
impl NativeCapture for PublicCapture {
 fn start(&self,mic:bool,system:bool)->i32{assert!(!mic&&system);self.active.store(true,Ordering::Release);0}
 fn stop(&self){self.active.store(false,Ordering::Release);}
 fn is_stopped(&self)->bool{!self.active.load(Ordering::Acquire)}
 fn set_source(&self,_:usize,_:bool){}
}
async fn until(check:impl Fn()->bool){
 tokio::time::timeout(Duration::from_secs(60),async{while !check(){tokio::time::sleep(Duration::from_millis(20)).await;}}).await.expect("real-model test condition timed out");
}
async fn public_audio(native:&PublicCapture,pcm:&[u8]){
 assert_eq!(pcm.len()%3200,0);
 let mut timer=tokio::time::interval(Duration::from_millis(100));timer.set_missed_tick_behavior(tokio::time::MissedTickBehavior::Delay);
 for packet in pcm.chunks(3200){timer.tick().await;assert!(!native.is_stopped());native_callback(1,packet.as_ptr(),3200,0.1,std::ptr::null());}
}
fn hash(value:&[u8])->String{hex_lower(Sha256::digest(value))}
#[tokio::test(flavor="multi_thread",worker_threads=4)]
#[ignore="explicit public speech + isolated real models + 18-second network outage"]
async fn public_speech_disconnect_reconnect_and_post_meeting_recovery(){
 let config:Value=serde_json::from_slice(&std::fs::read(std::env::var("YEOUL_OFFLINE_TEST_CONFIG").expect("explicit config required")).unwrap()).unwrap();
 let work=PathBuf::from(config["work"].as_str().unwrap());let dir=work.join("test-spool");std::fs::create_dir(&dir).unwrap();
 let pcm=std::fs::read(config["pcm"].as_str().unwrap()).unwrap();let after_pcm=std::fs::read(config["after_pcm"].as_str().unwrap()).unwrap();
 let token=std::fs::read_to_string(config["token_path"].as_str().unwrap()).unwrap().trim().to_owned();let endpoint=config["endpoint"].as_str().unwrap().to_owned();
 let events=Arc::new(Mutex::new(Vec::<(String,Value)>::new()));let observed=events.clone();let recovery_events=events.clone();let spool=dir.clone();
 let native=Arc::new(PublicCapture::default());
 let runtime=SessionRuntime{native:native.clone(),app:None,screens:None,timing:Timing::default(),offline_factory:Some(Arc::new(move|settings,meeting|{let e=recovery_events.clone();Capture::fixture(spool.clone(),settings.clone(),meeting.into(),Arc::new(move|name,value|e.lock().unwrap().push((name.into(),value))))})),events:Arc::new(move|name,value|observed.lock().unwrap().push((name.into(),value)))};
 let settings=Settings{endpoint:endpoint.clone(),mic_enabled:false,system_enabled:true,offline_recovery:true,save_transcript:true,mic_language:"ko".into(),system_language:"en".into(),translation_language:Some("ko".into()),fallback_language:Some("en".into()),meeting_title:"공개 음성 · 연결 중단과 오프라인 복구".into(),..Default::default()};
 let state=AppState(Arc::new(Inner{settings:Mutex::new(settings.clone()),snapshot:Mutex::new(Snapshot::default()),busy:AtomicBool::new(true),notes_busy:AtomicBool::new(false),notes_cancel:Mutex::new(None),compose_cancel:Mutex::new(None),live_question_cancel:Mutex::new(None),controls:Mutex::new(None)}));
 let(tx,rx)=mpsc::channel(8);let actor=tokio::spawn(run_connection(runtime,state.clone(),settings,token.clone(),rx,None));
 let ready_count=||events.lock().unwrap().iter().filter(|(n,e)|n=="server-event"&&e["type"]=="session.ready").count();
 until(||ready_count()==1&&!native.is_stopped()).await;
 let first_ready=events.lock().unwrap().iter().find(|(n,e)|n=="server-event"&&e["type"]=="session.ready").unwrap().1.clone();let meeting=first_ready["meeting_id"].as_str().unwrap();
 public_audio(&native,&pcm).await;
 until(||events.lock().unwrap().iter().any(|(n,e)|n=="server-event"&&e["type"]=="caption.final"&&e["status"]=="ok"&&!e["translation"].as_str().unwrap_or("").is_empty())).await;
 std::fs::write(work.join("outage.json"),"{\"seconds\":18}").unwrap();
 until(||state.0.snapshot.lock().unwrap().phase=="reconnecting"&&!native.is_stopped()).await;
 let outage_start=std::time::Instant::now();public_audio(&native,&pcm).await;
 until(||ready_count()==2&&state.0.snapshot.lock().unwrap().phase=="live"&&!native.is_stopped()).await;
 let recovery_wait=outage_start.elapsed().as_secs_f64();
 // The source restarts at the current live clock; no offline backlog may be sent.
 tokio::time::sleep(Duration::from_secs(1)).await;
 let trace=std::fs::read_to_string(work.join("events.jsonl")).unwrap();let rows:Vec<Value>=trace.lines().map(|s|serde_json::from_str(s).unwrap()).collect();let last_ready=rows.iter().rposition(|e|e["kind"]=="server_event"&&e["event"]["type"]=="session.ready").unwrap();
 assert!(!rows[last_ready+1..].iter().any(|e|e["kind"]=="live_pcm"),"offline PCM leaked into current live session");
 public_audio(&native,&after_pcm).await;
 until(||events.lock().unwrap().iter().any(|(n,e)|n=="server-event"&&e["type"]=="caption.final"&&e["session_id"]!=first_ready["session_id"]&&e["status"]=="ok"&&!e["translation"].as_str().unwrap_or("").is_empty())).await;
 tx.send(Control::Stop).await.unwrap();tokio::time::timeout(Duration::from_secs(45),actor).await.unwrap().unwrap();assert!(native.is_stopped());assert!(!ACTIVE.load(Ordering::Acquire));
 let paths=files(&dir).unwrap();assert_eq!(paths.len(),1,"one bounded offline span expected");let path=&paths[0];let sealed=std::fs::read(path).unwrap();assert_eq!(&sealed[..7],b"YEOULO1");
 let envelope=read(&[7u8;32],path).unwrap();assert_eq!(envelope.source,"system");assert_eq!(envelope.meeting_id,meeting);assert_eq!(envelope.transcript_revision,first_ready["transcript_revision"].as_u64().unwrap());
 let recovered_pcm=base64::engine::general_purpose::STANDARD.decode(&envelope.pcm16).unwrap();assert_eq!(recovered_pcm,pcm,"offline voice must match every public input sample");
 let before=library::request_with_token(&endpoint,&token,json!({"op":"get","meeting_id":meeting})).await.unwrap();assert_eq!(before["status"],"completed");assert!(before["recovered_segments"].as_array().unwrap().is_empty());
 std::fs::write(work.join("drop-receipt"),"once").unwrap();let first=std::time::Instant::now();let failed=recover_and_remove(path,envelope.clone(),&token).await;let first_s=first.elapsed().as_secs_f64();assert!(failed.is_err(),"injected lost receipt must fail");assert!(path.exists(),"ciphertext must remain until receipt");
 let committed=library::request_with_token(&endpoint,&token,json!({"op":"get","meeting_id":meeting})).await.unwrap();assert_eq!(committed["recovered_segments"].as_array().unwrap().len(),1);
 let retry=std::time::Instant::now();let result=recover_and_remove(path,read(&[7u8;32],path).unwrap(),&token).await.unwrap();let retry_s=retry.elapsed().as_secs_f64();assert!(!path.exists());assert_eq!(result["language"],"en");assert_eq!(result["target_language"],"ko");assert!(result["text"].as_str().unwrap().to_lowercase().contains("slow communication"));assert!(!result["translation"].as_str().unwrap().trim().is_empty());
 let after=library::request_with_token(&endpoint,&token,json!({"op":"get","meeting_id":meeting})).await.unwrap();assert_eq!(before["captions"],after["captions"],"fixed captions must not change");assert_eq!(committed["recovered_segments"],after["recovered_segments"],"receipt retry must not duplicate");
 let mut sessions=std::collections::HashSet::new();for(_,e)in events.lock().unwrap().iter().filter(|(n,e)|n=="server-event"&&e["type"]=="session.ready"){assert_eq!(e["meeting_id"],meeting);sessions.insert(e["session_id"].clone().to_string());}assert_eq!(sessions.len(),2);
 let summary=json!({"public_audio_only":true,"hardware_capture":false,"keychain_exercised":false,"callback_to_real_models":true,"logical_meetings":1,"ready_sessions":sessions.len(),"outage_s":18,"reconnect_since_drop_s":recovery_wait,"spool_segments":paths.len(),"spooled_pcm_s":pcm.len()as f64/32000.,"input_sha256":hash(&pcm),"recovered_sha256":hash(&recovered_pcm),"sample_exact":true,"no_live_replay":true,"failed_receipt_retained_ciphertext":true,"idempotent_receipt_retry":true,"ciphertext_removed_after_receipt":files(&dir).unwrap().is_empty(),"original_captions_unchanged":true,"caption_count":before["captions"].as_array().unwrap().len(),"first_recovery_s":first_s,"idempotent_retry_s":retry_s,"result":result,"meeting_id":meeting});
 std::fs::write(work.join("summary.json"),serde_json::to_vec_pretty(&summary).unwrap()).unwrap();std::fs::write(work.join("meeting-final.json"),serde_json::to_vec_pretty(&after).unwrap()).unwrap();
 let safe:Vec<Value>=events.lock().unwrap().iter().filter(|(n,_)|n=="client-gap"||n=="client-control-error").map(|(n,e)|json!({"name":n,"event":e})).collect();std::fs::write(work.join("client-notices.json"),serde_json::to_vec_pretty(&safe).unwrap()).unwrap();println!("public offline recovery passed: {}s PCM, {} fixed captions, lost receipt retained and idempotent retry completed",pcm.len()as f64/32000.,before["captions"].as_array().unwrap().len());
 *BRIDGE.get_or_init(||Mutex::new(None)).lock().unwrap()=None;
}
