//! Production connection-loop tests with synthetic PCM and a local WebSocket peer.
//! No native start/stop function, hardware, permissions, or Keychain is invoked.
use super::*;
use std::sync::atomic::AtomicUsize;
use tokio::{
    net::{TcpListener, TcpStream},
    task::JoinHandle,
};
use tokio_tungstenite::{accept_async, WebSocketStream};
static TEST_LOCK: tokio::sync::Mutex<()> = tokio::sync::Mutex::const_new(());
#[derive(Default)]
struct FakeCapture {
    active: AtomicBool,
    enabled: Mutex<[bool; 2]>,
    starts: AtomicUsize,
    stops: AtomicUsize,
    changes: Mutex<Vec<(usize, bool)>>,
    stuck: AtomicBool,
}
impl NativeCapture for FakeCapture {
    fn start(&self, mic: bool, system: bool) -> i32 {
        assert!(!self.active.swap(true, Ordering::AcqRel));
        *self.enabled.lock().unwrap() = [mic, system];
        self.starts.fetch_add(1, Ordering::AcqRel);
        0
    }
    fn stop(&self) {
        self.stops.fetch_add(1, Ordering::AcqRel);
        if !self.stuck.load(Ordering::Acquire) {
            self.active.store(false, Ordering::Release);
        }
    }
    fn is_stopped(&self) -> bool {
        !self.active.load(Ordering::Acquire)
    }
    fn set_source(&self, source: usize, enabled: bool) {
        self.enabled.lock().unwrap()[source] = enabled;
        self.changes.lock().unwrap().push((source, enabled));
    }
}
type Peer = WebSocketStream<TcpStream>;
struct Harness {
    native: Arc<FakeCapture>,
    state: AppState,
    events: Arc<Mutex<Vec<(String, Value)>>>,
    tx: mpsc::Sender<Control>,
    actor: JoinHandle<()>,
    listener: TcpListener,
    meeting_ids: Mutex<Vec<String>>,
    speaker_floors: Mutex<Vec<u64>>,
    resume_flags: Mutex<Vec<bool>>,
    preparation:Option<PreparationStart>,
}
impl Harness {
    async fn new(healthy: Duration) -> Self {
        Self::with_screens(healthy, None).await
    }
    async fn with_screens(
        healthy: Duration,
        screens: Option<Arc<dyn Fn(ScreenLifecycle) + Send + Sync>>,
    ) -> Self {
        Self::with_retention(healthy, screens, true).await
    }
    async fn with_retention(
        healthy: Duration,
        screens: Option<Arc<dyn Fn(ScreenLifecycle) + Send + Sync>>,
        save_transcript: bool,
    ) -> Self {
        Self::with_preparation(healthy,screens,save_transcript,None).await
    }
    async fn with_preparation(healthy:Duration,screens:Option<Arc<dyn Fn(ScreenLifecycle)+Send+Sync>>,save_transcript:bool,preparation:Option<PreparationStart>)->Self {
        Self::with_options(healthy,screens,save_transcript,preparation,None).await
    }
    async fn with_options(healthy:Duration,screens:Option<Arc<dyn Fn(ScreenLifecycle)+Send+Sync>>,save_transcript:bool,preparation:Option<PreparationStart>,spool:Option<std::path::PathBuf>)->Self {
        let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
        let mut settings = Settings::default();
        settings.save_transcript = save_transcript;
        settings.offline_recovery=spool.is_some();
        settings.endpoint = format!("ws://{}/ws", listener.local_addr().unwrap());
        let native = Arc::new(FakeCapture::default());
        let events = Arc::new(Mutex::new(Vec::new()));
        let captured = events.clone();
        let spool_events=events.clone();
        let offline_factory=spool.map(|dir|Arc::new(move|settings:&Settings,meeting:&str|{let events=spool_events.clone();offline::Capture::fixture(dir.clone(),settings.clone(),meeting.to_owned(),Arc::new(move|name,value|events.lock().unwrap().push((name.to_owned(),value))))}) as Arc<dyn Fn(&Settings,&str)->offline::Capture+Send+Sync>);
        let runtime = SessionRuntime {
            offline_factory,
            events: Arc::new(move |name, value| {
                let inject = name == "server-event" && value["test_inject_pcm"] == true;
                captured.lock().unwrap().push((name.to_owned(), value));
                if inject { raw_pcm(0, 42); }
            }),
            native: native.clone(),
            app: None,
            screens,
            timing: Timing {
                retry_base: Duration::from_millis(10),
                recovery_window: Duration::from_millis(500),
                healthy_interval: healthy,
                stop_timeout: Duration::from_millis(45),
                tick: Duration::from_millis(5),
            },
        };
        let state = AppState(Arc::new(Inner {
            settings: Mutex::new(settings.clone()),
            snapshot: Mutex::new(Snapshot::default()),
            busy: AtomicBool::new(true),
            notes_busy: AtomicBool::new(false),
            notes_cancel: Mutex::new(None),
            compose_cancel: Mutex::new(None),
            live_question_cancel: Mutex::new(None),
            controls: Mutex::new(None),
        }));
        let (tx, rx) = mpsc::channel(8);
        let actor = tokio::spawn(run_connection(
            runtime.clone(),
            state.clone(),
            settings,
            "synthetic-test-credential".into(),
            rx,
            preparation.clone(),
        ));
        Self {
            native,
            state,
            events,
            tx,
            actor,
            listener,
            meeting_ids: Mutex::new(Vec::new()),
            speaker_floors: Mutex::new(Vec::new()),
            resume_flags: Mutex::new(Vec::new()),
            preparation,
        }
    }
    async fn peer(&self, id: &str) -> Peer {
        self.peer_with_ack(id, Some("matching")).await
    }
    async fn peer_with_ack(&self, id: &str, acknowledgement: Option<&str>) -> Peer {
        let (tcp, _) = tokio::time::timeout(Duration::from_secs(2), self.listener.accept())
            .await
            .unwrap()
            .unwrap();
        let mut peer = accept_async(tcp).await.unwrap();
        let start = receive(&mut peer).await;
        assert_eq!(start["type"], "start");
        self.speaker_floors.lock().unwrap().push(start["next_speaker_number"].as_u64().unwrap());
        self.resume_flags.lock().unwrap().push(start["resuming"].as_bool().unwrap());
        assert_eq!(start["preparation"],serde_json::to_value(&self.preparation).unwrap());
        assert_eq!(
            start["save_transcript"],
            self.state.0.settings.lock().unwrap().save_transcript
        );
        self.meeting_ids
            .lock()
            .unwrap()
            .push(start["meeting_id"].as_str().unwrap().to_owned());
        assert!(self.native.is_stopped(), "No PCM before session.ready");
        let mut ready = json!({"type":"session.ready","language_detection":"selected_languages","session_id":id,"event_seq":0});
        if let Some(ack) = acknowledgement {
            ready["meeting_id"] = if ack == "matching" {
                start["meeting_id"].clone()
            } else {
                json!(ack)
            };
        }
        peer.send(Message::Text(ready.to_string().into()))
            .await
            .unwrap();
        wait(|| self.native.active.load(Ordering::Acquire)).await;
        peer
    }
    fn pcm(&self, source: usize, marker: u8) {
        if self.native.active.load(Ordering::Acquire) && self.native.enabled.lock().unwrap()[source]
        {
            raw_pcm(source, marker);
        }
    }
    fn terminal_interruptions(&self) -> usize {
        self.events
            .lock()
            .unwrap()
            .iter()
            .filter(|(name, value)| name == "client-gap" && value["interrupted"] == true)
            .count()
    }
    async fn finish(self, mut peer: Peer) {
        self.tx.send(Control::Stop).await.unwrap();
        assert_eq!(receive(&mut peer).await["type"], "stop");
        peer.send(Message::Text(
            json!({"type":"session.finished","session_id":"done","event_seq":100})
                .to_string()
                .into(),
        ))
        .await
        .unwrap();
        tokio::time::timeout(Duration::from_secs(2), self.actor)
            .await
            .unwrap()
            .unwrap();
        *BRIDGE.get_or_init(|| Mutex::new(None)).lock().unwrap() = None;
    }
}

#[tokio::test]
async fn ended_navigation_requires_acknowledged_storage_without_errors() {
    let _serial = TEST_LOCK.lock().await;
    for fail in [false, true] {
        let h = Harness::new(Duration::from_secs(30)).await;
        let mut peer = h.peer("saved-session").await;
        let state = h.state.clone();
        let id = h.meeting_ids.lock().unwrap()[0].clone();
        if fail {
            peer.send(Message::Text(
                json!({"type":"storage.error"}).to_string().into(),
            ))
            .await
            .unwrap();
        }
        h.finish(peer).await;
        assert_eq!(
            state.0.snapshot.lock().unwrap().ended_meeting_id,
            if fail { None } else { Some(id) }
        );
    }
}

#[tokio::test]
async fn completed_loop_without_matching_storage_ack_never_offers_saved_notes() {
    let _serial = TEST_LOCK.lock().await;
    for (retention, ack) in [
        (true, None),
        (true, Some("wrong-meeting")),
        (false, Some("matching")),
    ] {
        let h = Harness::with_retention(Duration::from_secs(30), None, retention).await;
        let peer = h.peer_with_ack("unacknowledged", ack).await;
        let state = h.state.clone();
        h.finish(peer).await;
        assert_eq!(state.0.snapshot.lock().unwrap().phase, "idle");
        assert!(state.0.snapshot.lock().unwrap().ended_meeting_id.is_none());
    }
}
#[tokio::test]
async fn production_meeting_suppression_controls_native_gate_and_upload_across_reconnect() {
    let _serial = TEST_LOCK.lock().await;
    let screens = screens::HeadlessScreenHarness::new(true);
    let lifecycle = screens.clone();
    let h = Harness::with_screens(
        Duration::from_secs(30),
        Some(Arc::new(move |event| lifecycle.lifecycle(event))),
    )
    .await;
    let mut peer = h.peer("suppression-a").await;
    assert!(screens.native_active());
    uploaded_screen(&h, &screens, "before-off").await;
    screens.suppress(true).unwrap();
    assert!(screens.globally_enabled());
    assert!(!screens.native_active());
    assert!(screens
        .inject(synthetic_screen("blocked", screen_time()))
        .await
        .unwrap()
        .is_none());
    h.tx.send(Control::Pause(true)).await.unwrap();
    assert_eq!(receive(&mut peer).await["type"], "pause");
    h.tx.send(Control::Pause(false)).await.unwrap();
    assert_eq!(receive(&mut peer).await["type"], "resume");
    wait(|| h.native.active.load(Ordering::Acquire)).await;
    assert!(!screens.native_active());
    peer.close(None).await.unwrap();
    peer = h.peer("suppression-b").await;
    assert!(!screens.native_active());
    assert!(screens.globally_enabled());
    assert!(screens
        .inject(synthetic_screen("still-blocked", screen_time()))
        .await
        .unwrap()
        .is_none());
    screens.suppress(false).unwrap();
    assert!(screens.native_active());
    uploaded_screen(&h, &screens, "after-unsuppress").await;
    assert_eq!(screens.status(), (2, 0));
    h.finish(peer).await;
}

fn synthetic_screen(capture_id: &str, captured_at: f64) -> Value {
    json!({
        "type": "screen.snapshot", "capture_id": capture_id, "captured_at": captured_at,
        "jpeg_base64": "synthetic-full", "thumbnail_base64": "synthetic-thumbnail",
        "ocr_text": "Shared slide PR #260", "app_name": "Teams", "window_title": "Shared content",
        "width": 64, "height": 48
    })
}
fn screen_time() -> f64 {
    std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .unwrap()
        .as_secs_f64()
}
async fn uploaded_screen(
    h: &Harness,
    screens: &screens::HeadlessScreenHarness,
    capture_id: &str,
) -> Value {
    let injection = screens.clone();
    let value = synthetic_screen(capture_id, screen_time());
    let upload = tokio::spawn(async move { injection.inject(value).await });
    let (tcp, _) = tokio::time::timeout(Duration::from_secs(2), h.listener.accept())
        .await
        .unwrap()
        .unwrap();
    let mut socket = tokio_tungstenite::accept_hdr_async(
        tcp,
        |request: &tokio_tungstenite::tungstenite::handshake::server::Request, response| {
            assert_eq!(request.uri().path(), "/library");
            assert_eq!(
                request.headers()["Authorization"],
                "Bearer synthetic-test-credential"
            );
            Ok(response)
        },
    )
    .await
    .unwrap();
    let request = receive(&mut socket).await;
    assert_eq!(request["op"], "add_snapshot");
    assert_eq!(request["capture_id"], capture_id);
    assert_eq!(request["jpeg_base64"], "synthetic-full");
    assert_eq!(request["thumbnail_base64"], "synthetic-thumbnail");
    assert_eq!(request["ocr_text"], "Shared slide PR #260");
    assert!(request["elapsed_ms"].as_u64().is_some());
    socket
        .send(Message::Text(
            json!({"ok":true,"result":{"id":"S000001"}})
                .to_string()
                .into(),
        ))
        .await
        .unwrap();
    let result = tokio::time::timeout(Duration::from_secs(2), upload)
        .await
        .unwrap()
        .unwrap()
        .unwrap()
        .unwrap();
    assert_eq!(result["id"], "S000001");
    request
}

#[tokio::test]
async fn production_saved_session_drives_authenticated_screen_upload_pause_and_reconnect() {
    let _serial = TEST_LOCK.lock().await;
    let screens = screens::HeadlessScreenHarness::new(true);
    let lifecycle = screens.clone();
    let h = Harness::with_screens(
        Duration::from_secs(30),
        Some(Arc::new(move |event| lifecycle.lifecycle(event))),
    )
    .await;
    assert!(screens
        .inject(synthetic_screen("before-ready", screen_time()))
        .await
        .unwrap()
        .is_none());
    let mut peer = h.peer("screen-session-a").await;
    let first = uploaded_screen(&h, &screens, "first").await;
    let meeting_id = h.meeting_ids.lock().unwrap()[0].clone();
    assert_eq!(first["meeting_id"], meeting_id);
    assert_eq!(first["session_id"], "screen-session-a");
    assert_eq!(screens.status(), (1, 0));

    let before_pause = screen_time();
    h.tx.send(Control::Pause(true)).await.unwrap();
    assert_eq!(receive(&mut peer).await["type"], "pause");
    assert!(screens
        .inject(synthetic_screen("paused", screen_time()))
        .await
        .unwrap()
        .is_none());
    h.tx.send(Control::Pause(false)).await.unwrap();
    assert_eq!(receive(&mut peer).await["type"], "resume");
    wait(|| h.native.active.load(Ordering::Acquire)).await;
    assert!(screens
        .inject(synthetic_screen("late-before-pause", before_pause))
        .await
        .unwrap()
        .is_none());
    let resumed = uploaded_screen(&h, &screens, "resumed").await;
    assert_eq!(resumed["meeting_id"], meeting_id);
    assert_eq!(resumed["session_id"], "screen-session-a");

    let before_reconnect = screen_time();
    peer.close(None).await.unwrap();
    peer = h.peer("screen-session-b").await;
    assert!(screens
        .inject(synthetic_screen("late-old-session", before_reconnect))
        .await
        .unwrap()
        .is_none());
    let reconnected = uploaded_screen(&h, &screens, "reconnected").await;
    assert_eq!(reconnected["meeting_id"], meeting_id);
    assert_eq!(reconnected["session_id"], "screen-session-b");
    assert_eq!(screens.status(), (3, 0));
    h.finish(peer).await;
    assert!(screens
        .inject(synthetic_screen("after-stop", screen_time()))
        .await
        .unwrap()
        .is_none());
    assert_eq!(screens.status(), (3, 0));
}
fn raw_pcm(source: usize, marker: u8) {
    let bytes = vec![marker; 3200];
    native_callback(
        source as i32,
        bytes.as_ptr(),
        bytes.len() as i32,
        0.1,
        std::ptr::null(),
    );
}

#[tokio::test]
async fn audio_is_not_starved_by_a_backlog_of_server_events() {
    use tokio::io::AsyncWriteExt;
    let _serial = TEST_LOCK.lock().await;
    let h = Harness::new(Duration::from_secs(30)).await;
    let mut peer = h.peer("event-flood").await;
    wait(|| h.state.0.snapshot.lock().unwrap().phase == "live").await;
    // A single write makes the event burst available before the PCM callback.
    // Server WebSocket frames are unmasked and each JSON payload is under 126 bytes.
    let first = br#"{"type":"test.flood","test_inject_pcm":true,"n":0}"#;
    let mut burst = Vec::new();
    burst.extend_from_slice(&[0x81, first.len() as u8]);
    burst.extend_from_slice(first);
    for n in 1..1000 {
        let body = json!({"type":"test.flood","n":n}).to_string();
        burst.extend_from_slice(&[0x81, body.len() as u8]);
        burst.extend_from_slice(body.as_bytes());
    }
    peer.get_mut().write_all(&burst).await.unwrap();
    let packet = receive(&mut peer).await;
    let (before_audio, age_ms) = {
        let events = h.events.lock().unwrap();
        let sent = events.iter().position(|(name, _)| name == "test-audio-sent").expect("audio send recorded");
        (events[..sent].iter().filter(|(name, value)| name == "server-event" && value["type"] == "test.flood").count(), events[sent].1["age_ms"].as_f64().unwrap())
    };
    assert_eq!(packet["type"], "audio");
    assert_eq!(marker(&packet), 42);
    println!("server_events_before_audio_send={before_audio} audio_age_ms={age_ms:.3}");
    wait(|| h.events.lock().unwrap().iter().filter(|(name, value)|
        name == "server-event" && value["type"] == "test.flood").count() == 1000).await;
    let order: Vec<u64> = h.events.lock().unwrap().iter().filter(|(name, value)|
        name == "server-event" && value["type"] == "test.flood")
        .map(|(_, value)| value["n"].as_u64().unwrap()).collect();
    assert_eq!(order, (0..1000).collect::<Vec<_>>());
    h.finish(peer).await;
    assert!(before_audio < 1000, "all {before_audio} server events were processed before queued audio");
}

#[tokio::test]
async fn pause_keeps_priority_over_queued_audio_and_server_events() {
    use tokio::io::AsyncWriteExt;
    let _serial = TEST_LOCK.lock().await;
    let h = Harness::new(Duration::from_secs(30)).await;
    let mut peer = h.peer("pause-under-flood").await;
    wait(|| h.state.0.snapshot.lock().unwrap().phase == "live").await;
    let body = br#"{"type":"test.flood"}"#;
    let mut burst = Vec::new();
    for _ in 0..1000 {
        burst.extend_from_slice(&[0x81, body.len() as u8]);
        burst.extend_from_slice(body);
    }
    peer.get_mut().write_all(&burst).await.unwrap();
    h.pcm(0, 43);
    h.tx.try_send(Control::Pause(true)).unwrap();
    assert_eq!(receive(&mut peer).await["type"], "pause");
    assert!(!h.native.active.load(Ordering::Acquire));
    h.finish(peer).await;
}

#[tokio::test(flavor = "multi_thread", worker_threads = 4)]
#[ignore = "explicit public PCM replay against an isolated model server"]
async fn public_pcm_replay_through_production_connection() {
    let _serial = TEST_LOCK.lock().await;
    let endpoint = std::env::var("YEOUL_REPLAY_ENDPOINT").unwrap();
    let token = std::fs::read_to_string(std::env::var("YEOUL_REPLAY_TOKEN_FILE").unwrap()).unwrap();
    let pcm = std::fs::read(std::env::var("YEOUL_REPLAY_PCM").unwrap()).unwrap();
    let output = std::env::var("YEOUL_REPLAY_OUTPUT").unwrap();
    assert!(!pcm.is_empty() && pcm.len() % 3200 == 0);
    let native = Arc::new(FakeCapture::default());
    let events: Arc<Mutex<Vec<Value>>> = Arc::new(Mutex::new(Vec::new()));
    let captured = events.clone();
    let origin: Arc<Mutex<Option<std::time::Instant>>> = Arc::new(Mutex::new(None));
    let clock = origin.clone();
    let runtime = SessionRuntime {
        native: native.clone(), app: None, screens: None, offline_factory: None, timing: Timing::default(),
        events: Arc::new(move |name, mut value| {
            if name == "client-gap" {
                value = json!({"type":"test.client-gap","detail":value});
            }
            if (name == "server-event" && value["type"] != "voice.checkpoint") || name == "client-gap" {
                if let Some(at) = *clock.lock().unwrap() {
                    value["receipt_s"] = json!(at.elapsed().as_secs_f64());
                    captured.lock().unwrap().push(value);
                }
            }
        }),
    };
    let mut settings = Settings::default();
    settings.endpoint = endpoint;
    settings.languages = std::env::var("YEOUL_REPLAY_LANGUAGES")
        .unwrap_or_else(|_| "ko,en".into())
        .split(',').map(str::to_owned).collect();
    settings.translation_language = Some("ko".into());
    settings.fallback_language = Some("en".into());
    settings.mic_enabled = false;
    settings.system_enabled = true;
    settings.save_transcript = false;
    settings.save_audio = false;
    let state = AppState(Arc::new(Inner {
        settings: Mutex::new(settings.clone()), snapshot: Mutex::new(Snapshot::default()),
        busy: AtomicBool::new(true), notes_busy: AtomicBool::new(false), notes_cancel: Mutex::new(None),
        compose_cancel: Mutex::new(None), live_question_cancel: Mutex::new(None), controls: Mutex::new(None),
    }));
    let (tx, rx) = mpsc::channel(8);
    let actor = tokio::spawn(run_connection(runtime, state.clone(), settings, token.trim().into(), rx, None));
    tokio::time::timeout(Duration::from_secs(180), async {
        while !native.active.load(Ordering::Acquire) {
            assert!(!actor.is_finished(), "connection ended before capture started");
            tokio::time::sleep(Duration::from_millis(20)).await;
        }
    }).await.expect("capture did not start");
    let start = std::time::Instant::now();
    *origin.lock().unwrap() = Some(start);
    for (index, chunk) in pcm.chunks(3200).enumerate() {
        let due = tokio::time::Instant::from_std(start) + Duration::from_millis((index as u64 + 1) * 100);
        tokio::time::sleep_until(due).await;
        assert!(native.active.load(Ordering::Acquire), "capture stopped during replay");
        native_callback(1, chunk.as_ptr(), chunk.len() as i32, 0.1, std::ptr::null());
    }
    tokio::time::timeout(Duration::from_secs(5), async {
        while state.0.snapshot.lock().unwrap().system_chunks < (pcm.len() / 3200) as u64 {
            assert!(!actor.is_finished(), "connection ended before all audio was sent");
            tokio::time::sleep(Duration::from_millis(5)).await;
        }
    }).await.expect("audio backlog did not drain");
    tx.send(Control::Stop).await.unwrap();
    tokio::time::timeout(Duration::from_secs(45), actor).await.expect("session did not finish").unwrap();
    *BRIDGE.get_or_init(|| Mutex::new(None)).lock().unwrap() = None;
    let data = events.lock().unwrap();
    assert!(data.iter().any(|e| e["type"] == "source.final" && e["text"].as_str().is_some_and(|s| !s.is_empty())));
    assert!(data.iter().any(|e| e["type"] == "caption.final"));
    std::fs::write(output, serde_json::to_vec_pretty(&*data).unwrap()).unwrap();
}

#[tokio::test]
async fn meter_updates_do_not_broadcast_session_state_for_each_audio_packet() {
    let _serial = TEST_LOCK.lock().await;
    let h = Harness::new(Duration::from_secs(30)).await;
    let mut peer = h.peer("meter").await;
    wait(|| h.state.0.snapshot.lock().unwrap().phase == "live").await;
    let initial_states = h.events.lock().unwrap().iter().filter(|(name, _)| name == "client-state").count();
    let started = tokio::time::Instant::now();
    let mut starts = [None, None];
    for seq in 0..4 {
        for source in 0..2 {
            h.pcm(source, (seq * 2 + source) as u8);
            let packet = receive(&mut peer).await;
            assert_eq!(packet["seq"], seq);
            assert_eq!(packet["source"], if source == 0 { "mic" } else { "system" });
            let start = packet["sample_start"].as_u64().unwrap();
            if let Some(previous) = starts[source] { assert_eq!(start, previous + 1600); }
            starts[source] = Some(start);
        }
        tokio::time::sleep(Duration::from_millis(55)).await;
    }
    wait(|| h.events.lock().unwrap().iter().any(|(name, _)| name == "client-meter")).await;
    let events = h.events.lock().unwrap();
    assert_eq!(events.iter().filter(|(name, _)| name == "client-state").count(), initial_states);
    let meters: Vec<_> = events.iter().filter(|(name, _)| name == "client-meter").collect();
    let allowed = 1 + (started.elapsed().as_millis() / 100) as usize;
    assert!(meters.len() <= allowed, "meter events must be coalesced: {}", meters.len());
    assert!(meters.iter().any(|(_, value)| value["micLevel"] == json!(0.1_f32) && value["systemLevel"] == json!(0.1_f32)));
    drop(events);
    let snapshot = h.state.0.snapshot.lock().unwrap().clone();
    assert_eq!((snapshot.mic_chunks, snapshot.system_chunks), (4, 4));
    h.tx.send(Control::Pause(true)).await.unwrap();
    wait(|| h.state.0.snapshot.lock().unwrap().paused).await;
    assert_eq!(receive(&mut peer).await["type"], "pause");
    assert!(h.events.lock().unwrap().iter().rev().any(|(name, value)| name == "client-state" && value["paused"] == true && value["micLevel"] == 0. && value["systemLevel"] == 0.));
    h.finish(peer).await;
}
fn status(source: usize, text: &str) {
    let text = std::ffi::CString::new(text).unwrap();
    native_callback(source as i32, std::ptr::null(), 0, 0., text.as_ptr());
}
async fn wait(predicate: impl Fn() -> bool) {
    tokio::time::timeout(Duration::from_secs(2), async {
        while !predicate() {
            tokio::time::sleep(Duration::from_millis(2)).await;
        }
    })
    .await
    .expect("condition timed out");
}
async fn receive(peer: &mut Peer) -> Value {
    tokio::time::timeout(Duration::from_secs(2), async {
        loop {
            match peer.next().await.unwrap().unwrap() {
                Message::Text(t) => break serde_json::from_str(&t).unwrap(),
                Message::Ping(p) => peer.send(Message::Pong(p)).await.unwrap(),
                other => panic!("Unexpected peer message: {other:?}"),
            }
        }
    })
    .await
    .expect("peer timed out")
}
fn marker(value: &Value) -> u8 {
    base64::engine::general_purpose::STANDARD
        .decode(value["pcm16"].as_str().unwrap())
        .unwrap()[0]
}
#[tokio::test]
async fn production_pause_stops_capture_and_transmission_and_resume_drops_backlog() {
    let _serial = TEST_LOCK.lock().await;
    let h = Harness::new(Duration::from_secs(30)).await;
    let mut peer = h.peer("a").await;
    h.pcm(0, 11);
    h.pcm(1, 22);
    let a = receive(&mut peer).await;
    let b = receive(&mut peer).await;
    assert_eq!((marker(&a), marker(&b)), (11, 22));
    h.tx.try_send(Control::Pause(true)).unwrap();
    raw_pcm(0, 99); // queued before the actor handles pause
    assert_eq!(receive(&mut peer).await["type"], "pause");
    assert!(h.native.is_stopped());
    for _ in 0..5 {
        h.pcm(0, 77);
    }
    assert!(
        tokio::time::timeout(Duration::from_millis(25), peer.next())
            .await
            .is_err(),
        "Paused audio must not be transmitted"
    );
    h.tx.send(Control::Pause(false)).await.unwrap();
    assert_eq!(receive(&mut peer).await["type"], "resume");
    wait(|| h.native.active.load(Ordering::Acquire)).await;
    h.pcm(0, 33);
    let resumed = receive(&mut peer).await;
    assert_eq!(marker(&resumed), 33, "No queued 99/paused 77 may replay");
    assert_eq!(resumed["seq"], 1);
    assert!(resumed["sample_start"].as_u64().unwrap() >= 3200);
    assert_eq!(h.native.starts.load(Ordering::Acquire), 2);
    h.finish(peer).await;
}
#[tokio::test]
async fn production_source_changes_merge_and_keep_the_other_capture_running() {
    let _serial = TEST_LOCK.lock().await;
    let h = Harness::new(Duration::from_secs(30)).await;
    let mut peer = h.peer("a").await;
    h.pcm(0, 1);
    h.pcm(1, 2);
    receive(&mut peer).await;
    let old_system = receive(&mut peer).await;
    h.tx.try_send(Control::Sources(Some(false), None)).unwrap();
    h.tx.try_send(Control::Sources(None, Some(false))).unwrap();
    let f = receive(&mut peer).await;
    let g = receive(&mut peer).await;
    assert_eq!(
        (f["type"].as_str(), f["source"].as_str()),
        (Some("flush"), Some("mic"))
    );
    assert_eq!(g["source"], "system");
    assert_eq!(*h.native.enabled.lock().unwrap(), [false, false]);
    assert_eq!(h.native.stops.load(Ordering::Acquire), 0);
    h.tx.send(Control::Sources(None, Some(true))).await.unwrap();
    wait(|| h.native.enabled.lock().unwrap()[1]).await;
    assert!(
        !h.native.enabled.lock().unwrap()[0],
        "A system toggle must not re-enable mic"
    );
    h.pcm(1, 3);
    let restarted = receive(&mut peer).await;
    assert_eq!(restarted["seq"], 1);
    assert!(
        restarted["sample_start"].as_u64().unwrap()
            >= old_system["sample_start"].as_u64().unwrap() + 1600
    );
    h.tx.send(Control::Sources(Some(true), None)).await.unwrap();
    wait(|| h.native.enabled.lock().unwrap()[0]).await;
    h.pcm(0, 4);
    let mic = receive(&mut peer).await;
    h.tx.send(Control::Sources(None, Some(false)))
        .await
        .unwrap();
    assert_eq!(receive(&mut peer).await["source"], "system");
    h.pcm(0, 5);
    let continuous = receive(&mut peer).await;
    assert_eq!(
        continuous["sample_start"].as_u64().unwrap(),
        mic["sample_start"].as_u64().unwrap() + 1600,
        "System mute must not reset/drop microphone PCM"
    );
    assert_eq!(h.native.starts.load(Ordering::Acquire), 1);
    assert_eq!(h.native.stops.load(Ordering::Acquire), 0);
    h.finish(peer).await;
}
#[tokio::test]
async fn production_device_change_realigns_only_the_restarted_input_and_flushes_it() {
    let _serial = TEST_LOCK.lock().await;
    let h = Harness::new(Duration::from_secs(30)).await;
    let mut peer = h.peer("a").await;
    h.pcm(0, 1);
    h.pcm(1, 2);
    let old_mic = receive(&mut peer).await;
    let old_system = receive(&mut peer).await;
    status(0, "device.changed:microphone");
    let flush = receive(&mut peer).await;
    assert_eq!(
        (flush["type"].as_str(), flush["source"].as_str()),
        (Some("flush"), Some("mic"))
    );
    tokio::time::sleep(Duration::from_millis(320)).await;
    h.pcm(0, 3);
    h.pcm(1, 4);
    let mic = receive(&mut peer).await;
    let system = receive(&mut peer).await;
    assert!(
        mic["sample_start"].as_u64().unwrap() > old_mic["sample_start"].as_u64().unwrap() + 1600,
        "Route downtime must remain in the mic sample clock"
    );
    assert_eq!(
        system["sample_start"].as_u64().unwrap(),
        old_system["sample_start"].as_u64().unwrap() + 1600,
        "Unchanged system clock must not be jitter-aligned"
    );
    status(0, "error:no_microphone_device");
    assert_eq!(receive(&mut peer).await["source"], "mic");
    h.finish(peer).await;
}
#[tokio::test]
async fn production_callback_overflow_stops_capture_interrupts_and_reconnects_with_a_finite_budget()
{
    let _serial = TEST_LOCK.lock().await;
    let h = Harness::new(Duration::from_secs(30)).await;
    let mut peer = h.peer("a").await;
    for attempt in 0..4 {
        // A synchronous burst prevents the current-thread actor from draining the
        // production bridge until it has actually overflowed.
        for _ in 0..=AUDIO_CAPACITY {
            raw_pcm(0, 42);
        }
        assert!(OVERFLOW.load(Ordering::Acquire));
        wait(|| h.native.stops.load(Ordering::Acquire) > attempt).await;
        wait(|| h.terminal_interruptions() > attempt).await;
        drop(peer);
        if attempt < 3 {
            peer = h.peer(&format!("new-{attempt}")).await;
        } else {
            break;
        }
    }
    tokio::time::timeout(Duration::from_secs(2), h.actor)
        .await
        .unwrap()
        .unwrap();
    assert_eq!(h.native.starts.load(Ordering::Acquire), 4);
    assert!(h.native.is_stopped());
    assert_eq!(h.state.0.snapshot.lock().unwrap().phase, "error");
    assert!(
        tokio::time::timeout(Duration::from_millis(100), h.listener.accept())
            .await
            .is_err(),
        "Immediate flapping must not retry forever"
    );
    *BRIDGE.get_or_init(|| Mutex::new(None)).lock().unwrap() = None;
}
#[tokio::test]
async fn production_healthy_intervals_restore_recovery_budget_across_more_than_four_losses() {
    let _serial = TEST_LOCK.lock().await;
    let h = Harness::new(Duration::from_millis(30)).await;
    let mut peer = h.peer("a").await;
    for loss in 0..5 {
        tokio::time::sleep(Duration::from_millis(40)).await;
        peer.close(None).await.unwrap();
        peer = h.peer(&format!("healthy-{loss}")).await;
    }
    assert_eq!(h.native.starts.load(Ordering::Acquire), 6);
    {
        let ids = h.meeting_ids.lock().unwrap();
        assert_eq!(ids.len(), 6);
        assert!(
            ids.iter().all(|id| id == &ids[0]),
            "Reconnects must stay in the same archived meeting"
        );
    }
    h.finish(peer).await;
}
#[test]
fn unreachable_server_uses_bounded_time_window_and_capped_backoff() {
    let start = tokio::time::Instant::now();
    let mut budget = RetryBudget::new(Duration::from_secs(30), Duration::from_secs(120));
    for offset in [0, 2, 6, 14, 30, 46, 62, 78, 94, 110] {
        let at = start + Duration::from_secs(offset);
        assert!(budget.failed(at));
        assert!(budget.delay(Duration::from_secs(2), at) <= Duration::from_secs(16));
        assert!(budget.delay(Duration::from_secs(2), at) <= budget.remaining(at));
    }
    assert!(!budget.failed(start + Duration::from_secs(120)));
    assert!(budget.delay(Duration::from_secs(2), start+Duration::from_secs(121)).is_zero());
}
#[tokio::test]
async fn temporary_unavailability_recovers_after_more_than_three_failed_connections() {
    let _serial = TEST_LOCK.lock().await;
    let h = Harness::new(Duration::from_secs(30)).await;
    for _ in 0..6 {
        let (tcp, _) = tokio::time::timeout(Duration::from_secs(1), h.listener.accept()).await.unwrap().unwrap();
        let mut peer = accept_async(tcp).await.unwrap();
        assert_eq!(receive(&mut peer).await["type"], "start");
        peer.close(None).await.unwrap();
        assert!(h.native.is_stopped());
    }
    let peer = h.peer("recovered-after-outage").await;
    assert!(h.native.active.load(Ordering::Acquire));
    assert_eq!(h.state.0.snapshot.lock().unwrap().phase, "live");
    h.finish(peer).await;
}
#[tokio::test]
async fn stop_interrupts_the_extended_recovery_window_without_restarting_capture() {
    let _serial = TEST_LOCK.lock().await;
    let h = Harness::new(Duration::from_secs(30)).await;
    for _ in 0..4 {
        let (tcp, _) = tokio::time::timeout(Duration::from_secs(1), h.listener.accept()).await.unwrap().unwrap();
        let mut peer = accept_async(tcp).await.unwrap();
        assert_eq!(receive(&mut peer).await["type"], "start");
        peer.close(None).await.unwrap();
    }
    tokio::time::sleep(Duration::from_millis(5)).await;
    h.tx.send(Control::Stop).await.unwrap();
    tokio::time::timeout(Duration::from_millis(100), h.actor).await.unwrap().unwrap();
    assert!(h.native.is_stopped());
    assert_eq!(h.native.starts.load(Ordering::Acquire),0);
    assert_eq!(h.state.0.snapshot.lock().unwrap().phase,"idle");
    *BRIDGE.get_or_init(||Mutex::new(None)).lock().unwrap()=None;
}
#[tokio::test]
async fn production_native_stop_timeout_terminates_pending_captions() {
    let _serial = TEST_LOCK.lock().await;
    let h = Harness::new(Duration::from_secs(30)).await;
    let mut peer = h.peer("a").await;
    peer.send(Message::Text(json!({"type":"source.partial","session_id":"a","event_seq":1,"source":"mic","utterance_id":"pending","text":"unfinished"}).to_string().into())).await.unwrap();
    wait(|| {
        h.events
            .lock()
            .unwrap()
            .iter()
            .any(|(name, v)| name == "server-event" && v["type"] == "source.partial")
    })
    .await;
    h.native.stuck.store(true, Ordering::Release);
    h.tx.send(Control::Pause(true)).await.unwrap();
    tokio::time::timeout(Duration::from_secs(2), h.actor)
        .await
        .unwrap()
        .unwrap();
    assert_eq!(h.state.0.snapshot.lock().unwrap().phase, "error");
    assert!(h
        .events
        .lock()
        .unwrap()
        .iter()
        .any(|(name, v)| name == "client-gap" && v["interrupted"] == true));
    h.native.active.store(false, Ordering::Release);
    *BRIDGE.get_or_init(|| Mutex::new(None)).lock().unwrap() = None;
}

#[tokio::test]
async fn production_initial_alignment_is_distinct_from_real_first_input_loss() {
    let _serial = TEST_LOCK.lock().await;
    let h = Harness::new(Duration::from_secs(30)).await;
    let mut peer = h.peer("a").await;
    tokio::time::sleep(Duration::from_millis(150)).await;
    h.pcm(1, 1);
    let system = receive(&mut peer).await;
    assert!(system["sample_start"].as_u64().unwrap() > 0);
    assert_eq!(system["initial_alignment"],true);
    peer.send(Message::Text(json!({"type":"audio.gap","session_id":"a","event_seq":1,"source":"system","start_sample":0,"end_sample":system["sample_start"]}).to_string().into())).await.unwrap();
    status(0, "audio.gap:80");
    h.pcm(0, 2);
    let mic = receive(&mut peer).await;
    assert!(mic.get("initial_alignment").is_none());
    peer.send(Message::Text(json!({"type":"audio.gap","session_id":"a","event_seq":2,"source":"mic","start_sample":0,"end_sample":mic["sample_start"]}).to_string().into())).await.unwrap();
    wait(|| {
        h.events
            .lock()
            .unwrap()
            .iter()
            .filter(|(name, v)| name == "server-event" && v["type"] == "audio.gap")
            .count()
            == 2
    })
    .await;
    let gaps: Vec<Value> = h
        .events
        .lock()
        .unwrap()
        .iter()
        .filter(|(name, v)| name == "server-event" && v["type"] == "audio.gap")
        .map(|(_, v)| v.clone())
        .collect();
    assert_eq!(gaps[0]["initial_alignment"], true);
    assert!(
        gaps[1].get("initial_alignment").is_none(),
        "A native-reported loss before the first packet must remain a real gap"
    );
    h.finish(peer).await;
}

#[test]
fn preparation_start_requires_saved_transcript_and_valid_revision() {
    let mut settings=Settings::default();let selection=Some(PreparationStart{id:"plan-1".into(),revision:2});
    assert!(validate_preparation_start(&selection,&settings).is_ok());settings.save_transcript=false;
    assert!(validate_preparation_start(&selection,&settings).is_err());assert!(validate_preparation_start(&None,&settings).is_ok());settings.save_transcript=true;
    for value in [PreparationStart{id:"bad id".into(),revision:2},PreparationStart{id:"p".into(),revision:0}]{assert!(validate_preparation_start(&Some(value),&settings).is_err());}
}

#[tokio::test]
async fn prepared_start_preserves_plan_id_and_revision_across_transport_reconnect() {
    let _serial=TEST_LOCK.lock().await;
    let h=Harness::with_preparation(Duration::from_secs(30),None,true,Some(PreparationStart{id:"plan-1".into(),revision:7})).await;
    let mut first=h.peer("first").await;first.close(None).await.unwrap();drop(first);
    let second=h.peer("second").await;
    assert_eq!(h.meeting_ids.lock().unwrap().len(),2);{let ids=h.meeting_ids.lock().unwrap();assert_eq!(ids[0],ids[1]);}
    h.finish(second).await;
}

#[tokio::test]
async fn invalid_preparation_is_terminal_before_audio_capture_and_is_not_retried() {
    let _serial=TEST_LOCK.lock().await;
    let h=Harness::with_preparation(Duration::from_secs(30),None,true,Some(PreparationStart{id:"stale".into(),revision:1})).await;
    let (tcp,_)=h.listener.accept().await.unwrap();let mut peer=accept_async(tcp).await.unwrap();let start=receive(&mut peer).await;assert_eq!(start["preparation"]["id"],"stale");
    peer.send(Message::Text(json!({"type":"preparation.error","error":"준비가 바뀌었습니다."}).to_string().into())).await.unwrap();
    tokio::time::timeout(Duration::from_secs(1),h.actor).await.unwrap().unwrap();assert_eq!(h.native.starts.load(Ordering::Acquire),0);assert_eq!(h.state.0.snapshot.lock().unwrap().phase,"error");
    assert!(tokio::time::timeout(Duration::from_millis(30),h.listener.accept()).await.is_err());
}

#[tokio::test]
async fn unsaved_transport_reuses_logical_meeting_and_sends_the_next_unused_voice_number() {
    let _serial=TEST_LOCK.lock().await;
    let h=Harness::with_retention(Duration::from_secs(30),None,false).await;
    let mut first=h.peer("voice-first").await;
    first.send(Message::Text(json!({"type":"source.final","session_id":"voice-first","speaker_id":4,"utterance_id":"u","text":"Final words","source":"mic","event_seq":1}).to_string().into())).await.unwrap();
    wait(||h.events.lock().unwrap().iter().any(|(name,value)|name=="server-event"&&value["speaker_id"]==4)).await;
    first.close(None).await.unwrap();drop(first);
    let second=h.peer("voice-second").await;
    assert_eq!(*h.speaker_floors.lock().unwrap(),vec![1,5]);
    assert_eq!(*h.resume_flags.lock().unwrap(),vec![false,true]);
    {let ids=h.meeting_ids.lock().unwrap();assert_eq!(ids[0],ids[1]);}
    h.finish(second).await;
    let fresh=Harness::with_retention(Duration::from_secs(30),None,false).await;
    let peer=fresh.peer("new-meeting").await;assert_eq!(*fresh.speaker_floors.lock().unwrap(),vec![1]);fresh.finish(peer).await;
}

#[test]
fn speaker_floor_is_monotone_and_ignores_malformed_labels() {
    assert_eq!(next_speaker_floor(3,&json!({"speaker_id":7})),8);
    assert_eq!(next_speaker_floor(8,&json!({"speaker_id":1,"next_speaker_number":5})),8);
    assert_eq!(next_speaker_floor(1,&json!({"next_speaker_number":9})),9);
    for value in [json!(-1),json!(0),json!(true),json!("99"),json!(1_000_002)] {assert_eq!(next_speaker_floor(3,&json!({"speaker_id":value,"next_speaker_number":value})),3);}
}

#[tokio::test]
async fn private_voice_recovery_survives_transport_loss_without_entering_webview_events() {
    let _serial=TEST_LOCK.lock().await;
    let h=Harness::with_retention(Duration::from_secs(30),None,false).await;
    let mut first=h.peer("first-private").await;let logical=h.meeting_ids.lock().unwrap()[0].clone();
    let private=json!({"type":"voice.checkpoint","session_id":"first-private","logical_meeting_id":logical,"event_seq":1,"status":"ready","token":"opaque-first","checkpoint_id":"0123456789abcdef0123456789abcdef"});
    first.send(Message::Text(private.to_string().into())).await.unwrap();
    let ack=receive(&mut first).await;assert_eq!(ack["api_version"],api_protocol::version());assert!(ack["request_id"].is_string());assert_eq!(ack["type"],"voice.checkpoint_ack");assert_eq!(ack["checkpoint_id"],"0123456789abcdef0123456789abcdef");
    first.send(Message::Text(json!({"type":"source.final","session_id":"first-private","event_seq":2,"speaker_id":2,"source":"system","utterance_id":"one","text":"Public transcript"}).to_string().into())).await.unwrap();
    wait(||h.events.lock().unwrap().iter().any(|(_,v)|v["type"]=="source.final")).await;
    assert!(!h.events.lock().unwrap().iter().any(|(_,v)|v["type"]=="voice.checkpoint"||v.to_string().contains("opaque-first")));
    first.close(None).await.unwrap();drop(first);
    let(tcp,_)=tokio::time::timeout(Duration::from_secs(2),h.listener.accept()).await.unwrap().unwrap();let mut second=accept_async(tcp).await.unwrap();let start=receive(&mut second).await;
    assert_eq!(start["voice_recovery"],2);assert_eq!(start["voice_checkpoint"],"opaque-first");assert_eq!(start["meeting_id"],logical);assert_eq!(start["next_speaker_number"],3);assert_eq!(start["resuming"],true);
    second.send(Message::Text(json!({"type":"session.ready","language_detection":"selected_languages","session_id":"second-private","speaker_continuity":"recovered","event_seq":1}).to_string().into())).await.unwrap();wait(||h.native.active.load(Ordering::Acquire)).await;
    let saved=h.state.0.settings.lock().unwrap().clone();assert!(!serde_json::to_string(&saved).unwrap().contains("opaque-first"));h.finish(second).await;
    let fresh=Harness::with_retention(Duration::from_secs(30),None,false).await;let(tcp,_)=tokio::time::timeout(Duration::from_secs(2),fresh.listener.accept()).await.unwrap().unwrap();let mut peer=accept_async(tcp).await.unwrap();let start=receive(&mut peer).await;
    assert!(start["voice_checkpoint"].is_null());assert_ne!(start["meeting_id"],logical);peer.send(Message::Text(json!({"type":"session.ready","language_detection":"selected_languages","session_id":"fresh","event_seq":1}).to_string().into())).await.unwrap();wait(||fresh.native.active.load(Ordering::Acquire)).await;fresh.finish(peer).await;
}

#[tokio::test]
async fn production_opted_in_recovery_keeps_handshake_pcm_and_gates_pause_sources_and_stop(){
    let _serial=TEST_LOCK.lock().await;
    let dir=std::env::temp_dir().join(format!("yeoul-connection-spool-{}",std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).unwrap().as_nanos()));std::fs::create_dir(&dir).unwrap();
    let h=Harness::with_options(Duration::from_secs(30),None,true,None,Some(dir.clone())).await;
    async fn handshake(h:&Harness)->(Peer,Value){let(tcp,_)=tokio::time::timeout(Duration::from_secs(2),h.listener.accept()).await.unwrap().unwrap();let mut peer=accept_async(tcp).await.unwrap();let start=receive(&mut peer).await;assert_eq!(start["type"],"start");(peer,start)}
    async fn ready(peer:&mut Peer,start:&Value,id:&str,ack:bool){peer.send(Message::Text(json!({"type":"session.ready","language_detection":"selected_languages","session_id":id,"meeting_id":if ack{start["meeting_id"].clone()}else{json!("unacknowledged")},"transcript_revision":7,"event_seq":0}).to_string().into())).await.unwrap();}
    let(mut first,start)=handshake(&h).await;assert!(h.native.is_stopped());raw_pcm(0,1);ready(&mut first,&start,"unacknowledged",false).await;wait(||h.state.0.snapshot.lock().unwrap().phase=="live").await;h.pcm(0,2);assert_eq!(marker(&receive(&mut first).await),2);
    first.close(None).await.unwrap();drop(first);wait(||h.state.0.snapshot.lock().unwrap().phase=="reconnecting").await;assert!(h.native.is_stopped());raw_pcm(0,3);
    let(mut acknowledged,start)=handshake(&h).await;raw_pcm(0,4);ready(&mut acknowledged,&start,"acknowledged",true).await;wait(||h.state.0.snapshot.lock().unwrap().phase=="live").await;h.pcm(0,5);assert_eq!(marker(&receive(&mut acknowledged).await),5);
    acknowledged.close(None).await.unwrap();drop(acknowledged);wait(||h.state.0.snapshot.lock().unwrap().phase=="reconnecting"&&h.native.active.load(Ordering::Acquire)).await;h.pcm(0,10);h.pcm(1,20);
    let(mut failed,_)=handshake(&h).await;assert!(h.native.active.load(Ordering::Acquire),"Offline capture must survive WebSocket open while the model prepares");h.pcm(0,11);
    h.tx.send(Control::Pause(true)).await.unwrap();wait(||h.state.0.snapshot.lock().unwrap().paused&&h.native.is_stopped()).await;raw_pcm(0,99);
    h.tx.send(Control::Sources(Some(false),None)).await.unwrap();wait(||!h.state.0.snapshot.lock().unwrap().mic_enabled).await;
    h.tx.send(Control::Pause(false)).await.unwrap();wait(||!h.state.0.snapshot.lock().unwrap().paused&&h.native.active.load(Ordering::Acquire)).await;raw_pcm(0,98);h.pcm(1,21);
    failed.close(None).await.unwrap();drop(failed);wait(||h.state.0.snapshot.lock().unwrap().phase=="reconnecting"&&h.native.active.load(Ordering::Acquire)).await;
    let(mut current,start)=handshake(&h).await;assert!(h.native.active.load(Ordering::Acquire));h.pcm(1,22);ready(&mut current,&start,"current",true).await;wait(||{let value=h.state.0.snapshot.lock().unwrap();value.phase=="live"&&value.session_id.as_deref()==Some("current")}).await;
    h.pcm(1,30);let live=receive(&mut current).await;assert_eq!(live["type"],"audio");assert_eq!(marker(&live),30,"The current live queue must never replay handshake PCM");assert_eq!(live["seq"],0);
    let native=h.native.clone();h.finish(current).await;assert!(native.is_stopped());
    let mut mic=Vec::new();let mut system=Vec::new();for(source,bytes,revision) in offline::fixture_markers(&dir){assert_eq!(revision,7);for packet in bytes.chunks(3200){assert_eq!(packet.len(),3200);assert!(packet.iter().all(|b|*b==packet[0]));if source=="mic"{mic.push(packet[0]);}else{system.push(packet[0]);}}}
    mic.sort();system.sort();assert_eq!(mic,vec![10,11]);assert_eq!(system,vec![20,21,22]);std::fs::remove_dir_all(dir).unwrap();
}
