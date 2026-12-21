//! Opt-in wall-clock soak of the production Rust transport against real models.
//! Replays public PCM at the native callback seam; never opens audio devices.
use super::*;
use std::fs::{File, OpenOptions};
use std::io::Write;
use std::sync::atomic::AtomicU64;

#[derive(Default)]
struct ReplayCapture { active: AtomicBool, sources: Mutex<[bool; 2]> }
impl NativeCapture for ReplayCapture {
    fn start(&self, mic: bool, system: bool) -> i32 {
        *self.sources.lock().unwrap() = [mic, system];
        self.active.store(true, Ordering::Release); 0
    }
    fn stop(&self) { self.active.store(false, Ordering::Release); }
    fn is_stopped(&self) -> bool { !self.active.load(Ordering::Acquire) }
    fn set_source(&self, source: usize, enabled: bool) { self.sources.lock().unwrap()[source] = enabled; }
}
fn log(file: &Arc<Mutex<File>>, value: Value) {
    let mut file = file.lock().unwrap();
    writeln!(file, "{value}").unwrap(); file.flush().unwrap();
}

#[tokio::test(flavor = "multi_thread", worker_threads = 4)]
#[ignore = "explicit public-audio soak; requires isolated local fault proxy and model server"]
async fn real_models_streaming_recovery_soak() {
    let path = std::env::var("YEOUL_SOAK_CONFIG").expect("YEOUL_SOAK_CONFIG is required");
    let config: Value = serde_json::from_slice(&std::fs::read(path).unwrap()).unwrap();
    let root = std::path::PathBuf::from(config["work"].as_str().unwrap());
    let file = Arc::new(Mutex::new(OpenOptions::new().create(true).truncate(true).write(true).open(root.join("events.jsonl")).unwrap()));
    let token = std::fs::read_to_string(config["token_path"].as_str().unwrap()).unwrap().trim().to_owned();
    let duration = config["duration_s"].as_f64().unwrap();
    let start = std::time::Instant::now();
    std::fs::write(root.join("run-start.json"),json!({"epoch":std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).unwrap().as_secs_f64()}).to_string()).unwrap();
    let native = Arc::new(ReplayCapture::default());
    let screens = screens::HeadlessScreenHarness::new(true);
    let screen_lifecycle = screens.clone();
    let events = file.clone();
    let session_count = Arc::new(AtomicU64::new(0));
    let count = session_count.clone();
    let phase = Arc::new(Mutex::new(String::new()));
    let phase_copy = phase.clone();
    let runtime = SessionRuntime {
        native: native.clone(), app: None, offline_factory:None, timing: Timing::default(),
        screens: Some(Arc::new(move |event| screen_lifecycle.lifecycle(event))),
        events: Arc::new(move |name, event| {
            if name == "client-state" {
                let key = format!("{}:{}:{}", event["phase"], event["paused"], event["sessionId"]);
                let mut previous = phase_copy.lock().unwrap();
                if *previous == key { return; }
                *previous = key;
                log(&events, json!({"at":start.elapsed().as_secs_f64(),"name":name,"event":event}));
            } else if name == "server-event" {
                if event["type"] == "session.ready" { count.fetch_add(1, Ordering::Relaxed); }
                // Explicit allowlist: never write credentials or voice checkpoints.
                let mut safe = serde_json::Map::new();
                for key in ["type","source","language","target_language","utterance_id","session_id","meeting_id","event_seq","start_sample","end_sample","source_revision","translation_revision","text","translation","status","stage","error","reason","is_final_source","cancelled_revision","initial_alignment","speaker_id","speaker_continuity","parts","part_index","version"] {
                    if let Some(value) = event.get(key) { safe.insert(key.into(), value.clone()); }
                }
                log(&events, json!({"at":start.elapsed().as_secs_f64(),"name":name,"event":safe}));
            } else if name == "client-gap" || name == "client-control-error" {
                log(&events, json!({"at":start.elapsed().as_secs_f64(),"name":name,"event":event}));
            }
        }),
    };
    let mut settings = Settings::default();
    settings.endpoint = config["endpoint"].as_str().unwrap().into();
    settings.languages = ["ko","en","ru","vi","km","bn"].map(String::from).to_vec();
    settings.mic_language = "en".into(); settings.system_language = "en".into();
    settings.translation_language = Some("ko".into()); settings.fallback_language = Some("en".into());
    settings.save_transcript = true; settings.auto_notes = false;
    let state = AppState(Arc::new(Inner {
        settings: Mutex::new(settings.clone()), snapshot: Mutex::new(Snapshot::default()),
        busy: AtomicBool::new(true), notes_busy: AtomicBool::new(false), notes_cancel: Mutex::new(None),
        compose_cancel: Mutex::new(None), live_question_cancel: Mutex::new(None), controls: Mutex::new(None),
    }));
    let (tx, rx) = mpsc::channel(8);
    let actor = tokio::spawn(run_connection(runtime, state.clone(), settings, token, rx, None));
    let running = Arc::new(AtomicBool::new(true));
    let keep_screens = running.clone();
    let screen_copy = screens.clone();
    let screen_log = file.clone();
    let images = config["images"].as_array().unwrap().clone();
    let shot_interval = config["snapshot_interval_s"].as_u64().unwrap_or(15);
    let screen_task = tokio::spawn(async move {
        let mut n = 0u64;
        while keep_screens.load(Ordering::Acquire) {
            tokio::time::sleep(Duration::from_secs(shot_interval)).await;
            if !keep_screens.load(Ordering::Acquire) { break; }
            n += 1;
            let mut value = images[(n as usize-1)%images.len()].clone();
            value["type"] = json!("screen.snapshot");
            value["captured_at"] = json!(std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).unwrap().as_secs_f64());
            let identity = format!("{:032x}",std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).unwrap().as_nanos());
            value["capture_id"] = json!(format!("{}-{}-{}-{}-{}",&identity[..8],&identity[8..12],&identity[12..16],&identity[16..20],&identity[20..]));
            let result = screen_copy.inject(value).await;
            let outcome = match result { Ok(Some(value)) => json!({"saved":true,"id":value["id"]}), Ok(None) => json!({"blocked":true}), Err(error) => json!({"error":error}) };
            log(&screen_log, json!({"at":start.elapsed().as_secs_f64(),"name":"snapshot-result","result":outcome,"counts":screen_copy.status()}));
        }
    });
    let pcm: Vec<Vec<u8>> = config["pcm"].as_array().unwrap().iter().map(|p|std::fs::read(p.as_str().unwrap()).unwrap()).collect();
    assert_eq!(pcm.len(), 2); assert_eq!(pcm[0].len(), pcm[1].len()); assert_eq!(pcm[0].len()%3200,0);
    let cycle_slots = pcm[0].len()/3200;
    let mut timer = tokio::time::interval(Duration::from_millis(100));
    timer.set_missed_tick_behavior(tokio::time::MissedTickBehavior::Skip);
    let mut pause_sent = false; let mut resume_sent = false; let mut max_lag = 0f64; let mut sent_blocks = 0u64;
    let mut last_progress = 0u64;
    loop {
        timer.tick().await;
        let elapsed = start.elapsed().as_secs_f64();
        if elapsed >= duration || actor.is_finished() { break; }
        if let Some(at) = config["pause_at_s"].as_f64() {
            if !pause_sent && elapsed>=at { tx.send(Control::Pause(true)).await.unwrap(); pause_sent=true; }
            if pause_sent && !resume_sent && elapsed>=at+config["pause_duration_s"].as_f64().unwrap_or(10.) { tx.send(Control::Pause(false)).await.unwrap(); resume_sent=true; }
        }
        let slot = (elapsed*10.).floor() as usize;
        max_lag = max_lag.max(elapsed-slot as f64/10.);
        let offset = slot%cycle_slots*3200;
        if native.active.load(Ordering::Acquire) {
            let enabled = *native.sources.lock().unwrap();
            for source in 0..2 {
                if enabled[source] {
                    let data = &pcm[source][offset..offset+3200];
                    native_callback(source as i32,data.as_ptr(),3200,0.1,std::ptr::null()); sent_blocks+=1;
                }
            }
        }
        if elapsed as u64/30 > last_progress {
            last_progress=elapsed as u64/30;
            let progress=json!({"at_s":elapsed,"sessions":session_count.load(Ordering::Relaxed),"phase":state.0.snapshot.lock().unwrap().phase,"screens":screens.status(),"sent_blocks":sent_blocks});
            std::fs::write(root.join("progress.json"),serde_json::to_vec_pretty(&progress).unwrap()).unwrap();
            println!("soak {}s sessions={} screens={:?}",elapsed as u64,session_count.load(Ordering::Relaxed),screens.status());
        }
    }
    running.store(false,Ordering::Release);
    if !actor.is_finished() { tx.send(Control::Stop).await.unwrap(); }
    let actor_ok=matches!(tokio::time::timeout(Duration::from_secs(40),actor).await,Ok(Ok(())));
    screen_task.abort(); let _=screen_task.await;
    *BRIDGE.get_or_init(||Mutex::new(None)).lock().unwrap()=None;
    let snapshot=serde_json::to_value(state.0.snapshot.lock().unwrap().clone()).unwrap();
    let summary=json!({"wall_s":start.elapsed().as_secs_f64(),"requested_s":duration,"sessions":session_count.load(Ordering::Relaxed),"screens":screens.status(),"actor_ok":actor_ok,"native_stopped":native.is_stopped(),"sent_blocks":sent_blocks,"max_slot_lag_s":max_lag,"final_state":snapshot});
    std::fs::write(root.join("summary.json"),serde_json::to_vec_pretty(&summary).unwrap()).unwrap();
    assert!(actor_ok); assert!(native.is_stopped());
    assert!(start.elapsed().as_secs_f64()>=duration,"transport stopped before soak duration; see summary");
}
