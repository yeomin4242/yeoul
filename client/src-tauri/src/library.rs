//! Authenticated collection transport. Credentials never enter the webview.
use super::*;
use api_protocol::ApiFailure;
use std::io::Write;
use std::process::{Command, Stdio};

pub(super) fn library_endpoint(endpoint: &str) -> Result<String, String> {
    let settings = Settings {
        endpoint: endpoint.to_owned(),
        ..Settings::default()
    };
    validate(&settings)?;
    let mut url = url::Url::parse(endpoint).map_err(|_| "서버 주소를 확인해 주세요.")?;
    // Keep any reverse-proxy prefix: /captions/ws -> /captions/library.
    let path = url.path().trim_end_matches('/');
    let prefix = path
        .strip_suffix("/ws")
        .ok_or("서버 주소는 /ws로 끝나야 합니다.")?;
    let path = format!("{prefix}/library");
    url.set_path(&path);
    Ok(url.to_string())
}

pub(super) async fn request_with_token(
    endpoint: &str,
    token: &str,
    value: Value,
) -> Result<Value, String> {
    request_with_progress(endpoint,token,value,None).await.map_err(String::from)
}

async fn request_with_progress(endpoint:&str,token:&str,value:Value,progress:Option<&(dyn Fn(Value)+Send+Sync)>)->Result<Value,ApiFailure>{
    let value=api_protocol::decorate(value);let id=value["request_id"].as_str().unwrap_or("").to_owned();
    request_with_progress_impl(endpoint,token,value,progress).await.map_err(|mut error|{error.request_id=id;error})
}
async fn request_with_progress_impl(endpoint:&str,token:&str,value:Value,progress:Option<&(dyn Fn(Value)+Send+Sync)>)->Result<Value,ApiFailure>{
    let op = value
        .get("op")
        .and_then(Value::as_str)
        .ok_or("회의록 요청을 확인해 주세요.")?
        .to_owned();
    if !api_protocol::supports(&op) || api_protocol::contract()["x-operations"][&op]["transport"]!="rpc" {return Err(ApiFailure::new("unsupported_operation","지원하지 않는 회의록 동작입니다.",""));}
    let value=api_protocol::decorate(value);
    let request_id=value["request_id"].as_str().filter(|s|!s.is_empty()&&s.len()<=80&&s.bytes().all(|c|c.is_ascii_alphanumeric()||c==b'_'||c==b'-')).ok_or("요청 번호를 확인해 주세요.")?.to_owned();
    if value["api_version"].as_u64()!=Some(api_protocol::version()){return Err(ApiFailure::new("unsupported_version","앱과 서버의 API 버전이 다릅니다.",&request_id));}
    if value.to_string().len() > 2 * 1024 * 1024 {
        return Err("회의록 내용이 너무 큽니다.".into());
    }
    let endpoint = library_endpoint(endpoint)?;
    let mut request = endpoint
        .into_client_request()
        .map_err(|_| "서버 주소를 확인해 주세요.")?;
    request.headers_mut().insert(
        "Authorization",
        HeaderValue::from_str(&format!("Bearer {token}"))
            .map_err(|_| "서버 토큰 형식을 확인해 주세요.")?,
    );
    // A 16MiB UTF-8 export can expand to 96MiB inside a JSON string. The
    // library transport must accept that envelope while remaining bounded.
    let config = tokio_tungstenite::tungstenite::protocol::WebSocketConfig::default()
        .max_message_size(Some(128 * 1024 * 1024))
        .max_frame_size(Some(128 * 1024 * 1024));
    let (mut socket, _) = tokio::time::timeout(
        Duration::from_secs(10),
        tokio_tungstenite::connect_async_with_config(request, Some(config), false),
    )
        .await
        .map_err(|_| ApiFailure::new("timeout","서버 연결 시간이 초과되었습니다.",&request_id))?
        .map_err(|error| match error {
            tokio_tungstenite::tungstenite::Error::Http(response) if response.status().as_u16()==401 => ApiFailure::new("unauthorized","서버 인증에 실패했습니다. 설정에서 토큰을 확인해 주세요.",&request_id),
            _ => ApiFailure::new("transport_error","회의록 서버에 연결하지 못했습니다. 서버 실행 상태를 확인해 주세요.",&request_id),
        })?;
    let identity=value["request_id"].clone();
    send(&mut socket, value)
        .await
        .map_err(|_| "회의록 요청을 보내지 못했습니다.")?;
    let receive = async {
        // Every model invocation has its own server deadline. Reset transport
        // inactivity on frames so valid multi-chunk meetings are not cut off by
        // a fixed overall 15-minute timer. Server WebSocket pings keep it alive.
        while let Some(frame) = tokio::time::timeout(
            Duration::from_secs(if op=="retranscribe" { 600 } else if op=="review_retry" || op=="recover_audio" || op == "revise_notes" || op == "generate" || op == "ask" || op=="ask_collection" || op=="ask_live" || op=="generate_preparation" || op=="suggest_terms" || op=="backup_restore" || op=="backup_review_recovery" || op=="backup_merge" || op=="backup_merge_catalog" || op=="backup_merge_preview" { 300 } else if op=="compose" { 150 } else if op=="enroll_voice_profile" { 60 } else { 30 }),
            socket.next(),
        )
        .await
        .map_err(|_| ApiFailure::new("timeout","회의록 연결 응답이 지연되었습니다. 저장 상태를 확인해 주세요.",&request_id))?
        {
            match frame {
                Ok(Message::Text(text)) => {
                    let response: Value = serde_json::from_str(&text)
                        .map_err(|_| "회의록 응답을 읽지 못했습니다.")?;
                    api_protocol::verify(&response,&request_id)?;
                    if op=="capabilities"&&response.get("api_version").is_none()&&response["ok"]==false{return Ok(json!({"legacy":true,"features":[]}));}
                    if (op=="compose" && response["type"]=="compose.progress") || (op=="ask_collection" && response["type"]=="question.progress") || (op=="ask_live" && response["type"]=="live_question.progress") || (op=="retranscribe" && response["type"]=="retranscribe.progress") {
                        if response["request_id"]!=identity { return Err("AI 작업 응답 번호가 다릅니다.".into()); }
                        if let Some(emit)=progress { emit(response); }
                        continue;
                    }
                    if response["ok"] == true {
                        if (op=="compose" || op=="suggest_terms" || op=="ask_live") && response["result"]["request_id"]!=identity {return Err("AI 작업 응답 번호가 다릅니다.".into());}
                        return Ok(response["result"].clone());
                    }
                    return Err(ApiFailure::from_response(&response,&request_id));
                }
                Ok(Message::Ping(payload)) => {
                    socket
                        .send(Message::Pong(payload))
                        .await
                        .map_err(|_| "회의록 연결이 끊겼습니다.")?;
                }
                Ok(Message::Close(_)) | Err(_) => break,
                _ => {}
            }
        }
        Err("회의록 연결이 끊겼습니다. 보관함을 새로고침해 주세요.".into())
    };
    receive.await
}

struct ComposeGuard { state:AppState, identity:String }
impl Drop for ComposeGuard {
    fn drop(&mut self) {
        let mut slot=self.state.0.compose_cancel.lock().unwrap();
        if slot.as_ref().is_some_and(|(id,_)|id==&self.identity) { *slot=None; }
    }
}

#[tauri::command]
pub(super) async fn compose_translation(app:tauri::AppHandle,state:tauri::State<'_,AppState>,mut request:Value)->Result<Value,String>{
    let identity=request["request_id"].as_str().filter(|id|!id.is_empty()&&id.len()<=80&&id.bytes().all(|c|c.is_ascii_alphanumeric()||c==b'_'||c==b'-')).ok_or("발언 준비 요청 번호를 확인해 주세요.")?.to_owned();
    let (cancel_tx,cancel_rx)=tokio::sync::oneshot::channel();
    {
        let mut slot=state.0.compose_cancel.lock().unwrap();
        if slot.as_ref().is_some_and(|(id,_)|id==&identity){return Err("같은 발언 준비 요청이 이미 진행 중입니다.".into());}
        if let Some((_,previous))=slot.take(){let _=previous.send(());}
        *slot=Some((identity.clone(),cancel_tx));
    }
    let _guard=ComposeGuard{state:state.inner().clone(),identity:identity.clone()};
    let settings=state.0.settings.lock().unwrap().clone();
    request["op"]=json!("compose");
    if request["session_id"].is_null(){
        request["context_enabled"]=json!(settings.context_enabled);
        request["meeting_topic"]=json!(settings.meeting_topic);
        request["reference_documents"]=json!(settings.reference_documents);
    }
    let token=tokio::task::spawn_blocking(||credential()?.get_password().map_err(|_|"설정에서 서버 토큰을 키체인에 저장해 주세요.".to_owned())).await.map_err(|_|"키체인에 접근하지 못했습니다.".to_owned())??;
    let emit=|value:Value| {let _=app.emit("compose-state",value);};
    tokio::select! {
        biased;
        _=cancel_rx=>Err("발언 준비 번역을 취소했습니다.".into()),
        result=request_with_progress(&settings.endpoint,&token,request,Some(&emit))=>result.map_err(String::from),
    }
}

#[tauri::command]
pub(super) fn cancel_composer(state:tauri::State<AppState>,request_id:String){
    let mut slot=state.0.compose_cancel.lock().unwrap();
    if slot.as_ref().is_some_and(|(id,_)|id==&request_id){if let Some((_,cancel))=slot.take(){let _=cancel.send(());}}
}

pub(super) struct NotesGuard(pub(super) Option<AppState>);
impl Drop for NotesGuard {
    fn drop(&mut self) {
        if let Some(state) = &self.0 {
            *state.0.notes_cancel.lock().unwrap() = None;
            state.0.notes_busy.store(false, Ordering::Release);
        }
    }
}

fn is_ai_operation(request:&Value)->bool{matches!(request["op"].as_str(),Some("review_retry"|"retranscribe"|"enroll_voice_profile"|"revise_notes"|"generate"|"ask"|"ask_collection"|"generate_preparation"|"suggest_terms"))}
fn begin_ai_operation(state:&AppState,request:&Value)->Result<(NotesGuard,Option<tokio::sync::oneshot::Receiver<()>>),String>{
    if !is_ai_operation(request){return Ok((NotesGuard(None),None));}
    if state.0.notes_busy.swap(true,Ordering::AcqRel){return Err("회의록 또는 질문 작업이 이미 진행 중입니다.".into());}
    let guard=NotesGuard(Some(state.clone()));
    if state.0.busy.load(Ordering::Acquire){return Err("회의를 종료한 뒤 AI 작업을 실행해 주세요.".into());}
    let identity=request.get("request_id").and_then(Value::as_str).unwrap_or("").to_owned();
    if (request["op"]=="suggest_terms"||request["op"]=="revise_notes")&&(identity.is_empty()||identity.len()>80||!identity.bytes().all(|c|c.is_ascii_alphanumeric()||c==b'_'||c==b'-')){return Err(if request["op"]=="revise_notes"{"수정 요청 번호를 확인해 주세요."}else{"용어 후보 요청 번호를 확인해 주세요."}.into());}
    let (tx,rx)=tokio::sync::oneshot::channel();*state.0.notes_cancel.lock().unwrap()=Some((identity,tx));Ok((guard,Some(rx)))
}

#[tauri::command]
pub(super) async fn library_request(
    app: tauri::AppHandle,
    state: tauri::State<'_, AppState>,
    request: Value,
) -> Result<Value, ApiFailure> {
    let request=api_protocol::decorate(request);
    let (_guard,cancellation)=begin_ai_operation(&state,&request)?;
    let endpoint = state.0.settings.lock().unwrap().endpoint.clone();
    let token = tokio::task::spawn_blocking(|| {
        credential()?
            .get_password()
            .map_err(|_| "설정에서 서버 토큰을 키체인에 저장해 주세요.".to_owned())
    })
    .await
    .map_err(|_| "키체인에 접근하지 못했습니다.".to_owned())??;
    let emit=|value:Value| {
        let channel = if value["type"]=="retranscribe.progress" { "retranscribe-progress" } else { "question-progress" };
        let _=app.emit(channel,value);
    };
    cancellable_request_with_progress(&endpoint, &token, request, cancellation, Some(&emit)).await
}

#[cfg(test)]
async fn cancellable_request(
    endpoint: &str,
    token: &str,
    request: Value,
    cancellation: Option<tokio::sync::oneshot::Receiver<()>>,
) -> Result<Value, String> {
    cancellable_request_with_progress(endpoint,token,request,cancellation,None).await.map_err(String::from)
}

async fn cancellable_request_with_progress(endpoint:&str,token:&str,request:Value,cancellation:Option<tokio::sync::oneshot::Receiver<()>>,progress:Option<&(dyn Fn(Value)+Send+Sync)>)->Result<Value,ApiFailure>{
    let request=api_protocol::decorate(request);
    let request_id=request["request_id"].as_str().unwrap_or("").to_owned();
    if let Some(cancelled) = cancellation {
        tokio::select! {
            biased;
            _ = cancelled => Err(ApiFailure::new("cancelled","AI 작업을 취소했습니다. 이전 정리본과 답변은 유지됩니다.",&request_id)),
            result = request_with_progress(endpoint, token, request, progress) => result,
        }
    } else {
        request_with_progress(endpoint, token, request, progress).await
    }
}

fn cancel_note_request(state:&AppState,expected:Option<&str>)->Result<(),String>{
    let mut slot=state.0.notes_cancel.lock().unwrap();
    if expected.is_some_and(|id|slot.as_ref().is_none_or(|(current,_)|current!=id)) {
        return Ok(());
    }
    if let Some((_,cancel))=slot.take(){let _=cancel.send(());Ok(())}
    else{Err("진행 중인 회의록 정리가 없습니다.".into())}
}
#[tauri::command]
pub(super) fn cancel_notes(state:tauri::State<AppState>,request_id:Option<String>)->Result<(),String>{
    cancel_note_request(&state,request_id.as_deref())
}

#[tauri::command]
pub(super) async fn copy_notes(text: String) -> Result<(), String> {
    if text.len() > 1_000_000 {
        return Err("복사할 내용이 너무 큽니다.".into());
    }
    tokio::task::spawn_blocking(move || {
        let mut child = Command::new("/usr/bin/pbcopy")
            .stdin(Stdio::piped())
            .stdout(Stdio::null())
            .stderr(Stdio::null())
            .spawn()
            .map_err(|_| "클립보드를 열지 못했습니다.".to_owned())?;
        let write = child
            .stdin
            .take()
            .ok_or("클립보드를 열지 못했습니다.")?
            .write_all(text.as_bytes());
        let result = child.wait().map_err(|_| "복사를 완료하지 못했습니다.")?;
        if write.is_err() || !result.success() {
            return Err("복사를 완료하지 못했습니다.".into());
        }
        Ok(())
    })
    .await
    .map_err(|_| "복사를 완료하지 못했습니다.".to_owned())?
}

#[cfg(test)]
mod tests {
    use super::*;
    use tokio::net::TcpListener;
    use tokio_tungstenite::accept_hdr_async;

    #[test]
    fn keeps_secure_proxy_prefix_and_rejects_unsafe_endpoints() {
        assert_eq!(
            library_endpoint("wss://home.example/captions/ws").unwrap(),
            "wss://home.example/captions/library"
        );
        assert_eq!(
            library_endpoint("ws://127.0.0.1:8765/ws").unwrap(),
            "ws://127.0.0.1:8765/library"
        );
        assert_eq!(
            library_endpoint("ws://100.64.10.20:8765/ws").unwrap(),
            "ws://100.64.10.20:8765/library"
        );
        assert_eq!(
            library_endpoint("wss://mac.tail1234.ts.net/ws").unwrap(),
            "wss://mac.tail1234.ts.net/library"
        );
        for url in [
            "ws://outside.example/ws",
            "wss://home.example/ws?token=bad",
            "wss://home.example/random",
        ] {
            assert!(library_endpoint(url).is_err());
        }
    }

    async fn mock_server(body: Value) -> (String, tokio::task::JoinHandle<Value>) {
        let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
        let endpoint = format!("ws://{}/ws", listener.local_addr().unwrap());
        let task = tokio::spawn(async move {
            let (stream, _) = listener.accept().await.unwrap();
            let mut socket = accept_hdr_async(
                stream,
                |request: &tokio_tungstenite::tungstenite::handshake::server::Request, response| {
                    assert_eq!(request.uri().path(), "/library");
                    assert_eq!(
                        request.headers()["Authorization"],
                        "Bearer private-test-token"
                    );
                    Ok(response)
                },
            )
            .await
            .unwrap();
            let request: Value =
                serde_json::from_str(socket.next().await.unwrap().unwrap().to_text().unwrap())
                    .unwrap();
            socket
                .send(Message::Text(body.to_string().into()))
                .await
                .unwrap();
            request
        });
        (endpoint, task)
    }

    #[tokio::test]
    async fn authenticated_rpc_unwraps_result_and_preserves_unicode() {
        let (endpoint, task) =
            mock_server(json!({"ok":true,"result":{"notes":"결정 사항 [C000001]"}})).await;
        let result = request_with_token(
            &endpoint,
            "private-test-token",
            json!({"op":"get","meeting_id":"a"}),
        )
        .await
        .unwrap();
        assert_eq!(result["notes"], "결정 사항 [C000001]");
        assert_eq!(task.await.unwrap()["meeting_id"], "a");
    }

    #[tokio::test]
    async fn reviewed_retention_operations_use_the_authenticated_transport() {
        for op in ["transcript_delete_preview", "transcript_delete_confirm", "retention_state", "retention_touch", "retention_preview", "retention_configure"] {
            let payload=json!({"op":op,"session_ids":["saved-session"],"days":30,"review_token":"opaque-review","confirmed":true});
            let(endpoint,task)=mock_server(json!({"ok":true,"result":{"policy":{"days":30}}})).await;
            let result=request_with_token(&endpoint,"private-test-token",payload.clone()).await.unwrap();
            assert_eq!(result["policy"]["days"],30);let mut sent=task.await.unwrap();assert_eq!(sent["api_version"],api_protocol::version());assert!(sent["request_id"].as_str().is_some_and(|s|!s.is_empty()));sent.as_object_mut().unwrap().remove("api_version");sent.as_object_mut().unwrap().remove("request_id");assert_eq!(sent,payload);
        }
    }

    #[tokio::test]
    async fn annotation_changes_pass_the_authenticated_transport_allowlist() {
        let (endpoint, task) = mock_server(json!({"ok":true,"result":{"revision":1}})).await;
        let payload = json!({"op":"update_annotations","meeting_id":"m","expected_revision":0,
            "operation":{"type":"save_raw_notes","text":"내 메모"}});
        let result = request_with_token(&endpoint,"private-test-token",payload.clone()).await.unwrap();
        assert_eq!(result["revision"],1);
        let mut sent=task.await.unwrap();assert_eq!(sent["api_version"],api_protocol::version());assert!(sent["request_id"].as_str().is_some_and(|s|!s.is_empty()));sent.as_object_mut().unwrap().remove("api_version");sent.as_object_mut().unwrap().remove("request_id");assert_eq!(sent,payload);
    }

    #[tokio::test]
    async fn export_transports_a_valid_file_whose_json_frame_exceeds_sixteen_mib() {
        // File bytes remain below 16MiB, but JSON escaping doubles this payload.
        let content = "\"".repeat(9 * 1024 * 1024);
        let (endpoint, task) = mock_server(json!({"ok":true,"result":{"content":content}})).await;
        let response = request_with_token(&endpoint,"private-test-token",json!({"op":"export","meeting_id":"m"})).await;
        assert!(response.is_ok(), "A valid export must fit the response transport");
        assert_eq!(response.unwrap()["content"].as_str().unwrap().len(),9*1024*1024);
        assert_eq!(task.await.unwrap()["op"],"export");
    }

    #[test]
    fn review_retry_owns_ai_exclusion_and_cancellation_until_its_guard_is_dropped(){
        let state=AppState(Arc::new(Inner{settings:Mutex::new(Settings::default()),snapshot:Mutex::new(Snapshot::default()),busy:AtomicBool::new(false),notes_busy:AtomicBool::new(false),notes_cancel:Mutex::new(None),compose_cancel:Mutex::new(None),live_question_cancel:Mutex::new(None),controls:Mutex::new(None)}));
        let request=json!({"op":"review_retry","meeting_id":"m"});assert!(is_ai_operation(&request));assert!(!is_ai_operation(&json!({"op":"get"})));
        let(guard,cancel)=begin_ai_operation(&state,&request).unwrap();assert!(state.0.notes_busy.load(Ordering::Acquire));assert!(begin_ai_operation(&state,&json!({"op":"generate"})).is_err());
        let mut receiver=cancel.unwrap();cancel_note_request(&state,None).unwrap();assert!(receiver.try_recv().is_ok());assert!(state.0.notes_busy.load(Ordering::Acquire));drop(guard);assert!(!state.0.notes_busy.load(Ordering::Acquire));
        state.0.busy.store(true,Ordering::Release);assert!(begin_ai_operation(&state,&request).is_err());assert!(!state.0.notes_busy.load(Ordering::Acquire));assert!(state.0.notes_cancel.lock().unwrap().is_none());
    }

    #[test]
    fn scoped_vocabulary_cancel_cannot_cancel_another_task() {
        let state=AppState(Arc::new(Inner{settings:Mutex::new(Settings::default()),snapshot:Mutex::new(Snapshot::default()),busy:AtomicBool::new(false),notes_busy:AtomicBool::new(false),notes_cancel:Mutex::new(None),compose_cancel:Mutex::new(None),live_question_cancel:Mutex::new(None),controls:Mutex::new(None)}));
        let(tx,mut rx)=tokio::sync::oneshot::channel();
        *state.0.notes_cancel.lock().unwrap()=Some(("terms-new".into(),tx));
        assert!(cancel_note_request(&state,Some("terms-old")).is_ok());
        assert!(rx.try_recv().is_err());
        assert!(state.0.notes_cancel.lock().unwrap().is_some());
        assert!(cancel_note_request(&state,Some("terms-new")).is_ok());
        assert!(rx.try_recv().is_ok());
        let(tx,mut rx)=tokio::sync::oneshot::channel();
        *state.0.notes_cancel.lock().unwrap()=Some(("".into(),tx));
        assert!(cancel_note_request(&state,None).is_ok());
        assert!(rx.try_recv().is_ok());
    }
    #[tokio::test]
    async fn vocabulary_result_ids_are_checked_in_authenticated_transport() {
        let(endpoint,task)=mock_server(json!({"ok":true,"result":{"request_id":"terms-1","candidates":[]}})).await;
        assert!(request_with_token(&endpoint,"private-test-token",json!({"op":"suggest_terms","request_id":"terms-1"})).await.is_ok());
        assert_eq!(task.await.unwrap()["op"],"suggest_terms");
        let(endpoint,task)=mock_server(json!({"ok":true,"result":{"request_id":"terms-old","candidates":[]}})).await;
        assert!(request_with_token(&endpoint,"private-test-token",json!({"op":"suggest_terms","request_id":"terms-1"})).await.is_err());
        task.await.unwrap();
    }

    #[tokio::test]
    async fn archive_management_operations_use_authenticated_transport() {
        for op in ["preparations","get_preparation","save_preparation","archive_preparation","generate_preparation","glossary","save_glossary","auto_notes_status","cancel_auto_notes","retry_auto_notes","export","catalog","update_metadata","notes_history","notes_version","restore_version","trash","restore_trash","templates","save_template","archive_template","question_history","ask","collection_scope","collection_history","collection_scopes","ask_collection","saved_questions","save_saved_question","archive_saved_question"] {
            let (endpoint,task)=mock_server(json!({"ok":true,"result":{}})).await;
            request_with_token(&endpoint,"private-test-token",json!({"op":op,"meeting_id":"m"})).await.unwrap();
            assert_eq!(task.await.unwrap()["op"],op);
        }
    }

    #[tokio::test]
    async fn composer_streams_matching_progress_and_keeps_credentials_in_headers() {
        let listener=TcpListener::bind("127.0.0.1:0").await.unwrap();
        let endpoint=format!("ws://{}/ws",listener.local_addr().unwrap());
        let peer=tokio::spawn(async move {
            let (stream,_)=listener.accept().await.unwrap();let mut ws=tokio_tungstenite::accept_async(stream).await.unwrap();
            let input:Value=serde_json::from_str(ws.next().await.unwrap().unwrap().to_text().unwrap()).unwrap();
            assert_eq!(input["text"],"내일 확인");assert!(input.get("token").is_none());
            for body in [json!({"type":"compose.progress","request_id":"draft-1","phase":"waiting","text":""}),json!({"type":"compose.progress","request_id":"draft-1","phase":"translating","text":"Tomorrow"}),json!({"ok":true,"result":{"request_id":"draft-1","status":"done","text":"Tomorrow."}})] {
                ws.send(Message::Text(body.to_string().into())).await.unwrap();
            }
        });
        let progress=Arc::new(Mutex::new(Vec::new()));let received=progress.clone();let emit=move |value:Value|received.lock().unwrap().push(value);
        let result=request_with_progress(&endpoint,"test-token",json!({"op":"compose","request_id":"draft-1","text":"내일 확인"}),Some(&emit)).await.unwrap();
        assert_eq!(result["text"],"Tomorrow.");assert_eq!(progress.lock().unwrap().len(),2);peer.await.unwrap();
    }

    #[tokio::test]
    async fn whole_archive_question_progress_is_request_bound() {
        for request_id in ["archive-new","archive-old"] {
            let listener=TcpListener::bind("127.0.0.1:0").await.unwrap();
            let endpoint=format!("ws://{}/ws",listener.local_addr().unwrap());
            let peer=tokio::spawn(async move {
                let (stream,_)=listener.accept().await.unwrap();let mut ws=tokio_tungstenite::accept_async(stream).await.unwrap();
                let _:Value=serde_json::from_str(ws.next().await.unwrap().unwrap().to_text().unwrap()).unwrap();
                ws.send(Message::Text(json!({"type":"question.progress","request_id":request_id,"stage":"scanning","processed_meetings":21,"total_meetings":55}).to_string().into())).await.unwrap();
                if request_id=="archive-new" {ws.send(Message::Text(json!({"ok":true,"result":{"found":false}}).to_string().into())).await.unwrap();}
            });
            let progress=Arc::new(Mutex::new(Vec::new()));let received=progress.clone();let emit=move |value:Value|received.lock().unwrap().push(value);
            let result=request_with_progress(&endpoint,"private-test-token",json!({"op":"ask_collection","request_id":"archive-new","selector":{},"fingerprint":"abc"}),Some(&emit)).await;
            if request_id=="archive-new" {assert_eq!(result.unwrap()["found"],false);assert_eq!(progress.lock().unwrap()[0]["processed_meetings"],21);} else {assert!(result.unwrap_err().error.contains("번호"));assert!(progress.lock().unwrap().is_empty());}
            peer.await.unwrap();
        }
    }

    #[tokio::test]
    async fn composer_refuses_a_response_from_another_revision() {
        let (endpoint,peer)=mock_server(json!({"ok":true,"result":{"request_id":"old","text":"stale"}})).await;
        let result=request_with_token(&endpoint,"private-test-token",json!({"op":"compose","request_id":"latest"})).await;
        assert!(result.unwrap_err().contains("번호"));peer.await.unwrap();
    }

    #[tokio::test]
    async fn live_question_progress_and_result_are_bound_to_the_current_request() {
        for sent_id in ["live-new","live-old"] {
            let listener=TcpListener::bind("127.0.0.1:0").await.unwrap();
            let endpoint=format!("ws://{}/ws",listener.local_addr().unwrap());
            let peer=tokio::spawn(async move {
                let(stream,_)=listener.accept().await.unwrap();let mut ws=tokio_tungstenite::accept_async(stream).await.unwrap();
                let input:Value=serde_json::from_str(ws.next().await.unwrap().unwrap().to_text().unwrap()).unwrap();
                assert_eq!(input["op"],"ask_live");assert_eq!(input["session_id"],"session");assert!(input.get("token").is_none());
                ws.send(Message::Text(json!({"type":"live_question.progress","request_id":sent_id,"phase":"waiting"}).to_string().into())).await.unwrap();
                if sent_id=="live-new" {ws.send(Message::Text(json!({"ok":true,"result":{"request_id":sent_id,"status":"done"}}).to_string().into())).await.unwrap();}
            });
            let progress=Arc::new(Mutex::new(Vec::new()));let received=progress.clone();let emit=move |value:Value|received.lock().unwrap().push(value);
            let result=request_with_progress(&endpoint,"private-test-token",json!({"op":"ask_live","request_id":"live-new","session_id":"session","question":"What did we agree?"}),Some(&emit)).await;
            if sent_id=="live-new" {assert_eq!(result.unwrap()["status"],"done");assert_eq!(progress.lock().unwrap().len(),1);} else {assert!(result.unwrap_err().error.contains("번호"));assert!(progress.lock().unwrap().is_empty());}
            peer.await.unwrap();
        }
        let(endpoint,peer)=mock_server(json!({"ok":true,"result":{"request_id":"wrong","status":"done"}})).await;
        assert!(request_with_token(&endpoint,"private-test-token",json!({"op":"ask_live","request_id":"live-new"})).await.unwrap_err().contains("번호"));peer.await.unwrap();
    }

    #[test]
    fn live_question_cleanup_is_independent_of_drafts_and_preserves_newer_request() {
        let state=AppState(Arc::new(Inner{settings:Mutex::new(Settings::default()),snapshot:Mutex::new(Snapshot::default()),busy:AtomicBool::new(false),notes_busy:AtomicBool::new(false),notes_cancel:Mutex::new(None),compose_cancel:Mutex::new(None),live_question_cancel:Mutex::new(None),controls:Mutex::new(None)}));
        let(tx,mut rx)=tokio::sync::oneshot::channel();*state.0.live_question_cancel.lock().unwrap()=Some(("new".into(),tx));
        let(draft,_)=tokio::sync::oneshot::channel();*state.0.compose_cancel.lock().unwrap()=Some(("draft".into(),draft));
        drop(LiveQuestionGuard{state:state.clone(),identity:"old".into()});
        assert_eq!(state.0.live_question_cancel.lock().unwrap().as_ref().unwrap().0,"new");assert!(rx.try_recv().is_err());
        drop(LiveQuestionGuard{state:state.clone(),identity:"new".into()});
        assert!(state.0.live_question_cancel.lock().unwrap().is_none());assert_eq!(state.0.compose_cancel.lock().unwrap().as_ref().unwrap().0,"draft");
    }

    #[test]
    fn older_composer_cleanup_cannot_remove_a_newer_cancellation_handle() {
        let state=AppState(Arc::new(Inner{settings:Mutex::new(Settings::default()),snapshot:Mutex::new(Snapshot::default()),busy:AtomicBool::new(false),notes_busy:AtomicBool::new(false),notes_cancel:Mutex::new(None),compose_cancel:Mutex::new(None),live_question_cancel:Mutex::new(None),controls:Mutex::new(None)}));
        let(tx,mut rx)=tokio::sync::oneshot::channel();*state.0.compose_cancel.lock().unwrap()=Some(("new".into(),tx));
        drop(ComposeGuard{state:state.clone(),identity:"old".into()});
        assert_eq!(state.0.compose_cancel.lock().unwrap().as_ref().unwrap().0,"new");
        assert!(matches!(rx.try_recv(),Err(tokio::sync::oneshot::error::TryRecvError::Empty)));
        drop(ComposeGuard{state:state.clone(),identity:"new".into()});assert!(state.0.compose_cancel.lock().unwrap().is_none());
    }

    #[tokio::test]
    async fn rpc_surfaces_safe_server_rejection() {
        let (endpoint, task) =
            mock_server(json!({"ok":false,"error":"회의를 종료해 주세요."})).await;
        assert_eq!(
            request_with_token(
                &endpoint,
                "private-test-token",
                json!({"op":"generate","meeting_id":"a"})
            )
            .await
            .unwrap_err(),
            "회의를 종료해 주세요."
        );
        task.await.unwrap();
    }
    #[tokio::test]
    async fn explicit_cancel_closes_summary_socket_before_any_result() {
        let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
        let endpoint = format!("ws://{}/ws", listener.local_addr().unwrap());
        let (entered_tx, entered_rx) = tokio::sync::oneshot::channel();
        let peer = tokio::spawn(async move {
            let (stream, _) = listener.accept().await.unwrap();
            let mut socket = tokio_tungstenite::accept_async(stream).await.unwrap();
            let _ = socket.next().await.unwrap().unwrap();
            entered_tx.send(()).unwrap();
            // Cancellation drops the actual TCP/WebSocket connection, allowing
            // the server watcher to cancel and drain Qwen cooperatively.
            assert!(matches!(
                socket.next().await,
                None | Some(Err(_)) | Some(Ok(Message::Close(_)))
            ));
        });
        let (cancel_tx, cancel_rx) = tokio::sync::oneshot::channel();
        let task = tokio::spawn(async move {
            cancellable_request(
                &endpoint,
                "private-test-token",
                json!({"op":"revise_notes","meeting_id":"a","request_id":"revision-1"}),
                Some(cancel_rx),
            )
            .await
        });
        entered_rx.await.unwrap();
        cancel_tx.send(()).unwrap();
        assert!(task.await.unwrap().unwrap_err().contains("취소"));
        tokio::time::timeout(Duration::from_secs(1), peer)
            .await
            .unwrap()
            .unwrap();
    }

    #[tokio::test]
    async fn probe_server_connection_validates_token_and_endpoint_and_measures_latency() {
        assert!(probe_server_connection("ws://127.0.0.1:8765/ws", "   ")
            .await
            .is_err());
        assert!(probe_server_connection("http://example.com/ws", "tok")
            .await
            .is_err());
        let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
        let endpoint = format!("ws://{}/ws", listener.local_addr().unwrap());
        let peer = tokio::spawn(async move {
            let (stream, _) = listener.accept().await.unwrap();
            let mut socket = tokio_tungstenite::accept_async(stream).await.unwrap();
            let frame = socket.next().await.unwrap().unwrap();
            let req: Value = serde_json::from_str(frame.to_text().unwrap()).unwrap();
            assert_eq!(req["op"], "capabilities");
            let reply = json!({
                "ok": true,
                "api_version": api_protocol::version(),
                "request_id": req["request_id"],
                "data": { "api_version": api_protocol::version() }
            });
            socket
                .send(Message::Text(reply.to_string().into()))
                .await
                .unwrap();
        });
        let result = probe_server_connection(&endpoint, "valid-token").await.unwrap();
        assert_eq!(result["ok"], true);
        assert!(result["latency_ms"].as_u64().is_some());
        peer.await.unwrap();
    }

    #[tokio::test]
    async fn probe_server_connection_reads_inline_model_health_from_capabilities() {
        let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
        let endpoint = format!("ws://{}/ws", listener.local_addr().unwrap());
        let peer = tokio::spawn(async move {
            let (stream, _) = listener.accept().await.unwrap();
            let mut socket = tokio_tungstenite::accept_async(stream).await.unwrap();
            let frame = socket.next().await.unwrap().unwrap();
            let req: Value = serde_json::from_str(frame.to_text().unwrap()).unwrap();
            assert_eq!(req["op"], "capabilities");
            let reply = json!({
                "ok": true,
                "api_version": api_protocol::version(),
                "request_id": req["request_id"],
                "result": {
                    "api_version": api_protocol::version(),
                    "loaded_models": ["cohere", "speaker_embeddings"],
                    "unavailable_models": [],
                    "model_prewarm": "ready"
                }
            });
            socket
                .send(Message::Text(reply.to_string().into()))
                .await
                .unwrap();
        });
        let result = probe_server_connection(&endpoint, "valid-token").await.unwrap();
        assert_eq!(result["ok"], true);
        assert_eq!(result["api_version"], json!(api_protocol::version()));
        assert_eq!(result["loaded_models"], json!(["cohere", "speaker_embeddings"]));
        assert_eq!(result["unavailable_models"], json!([]));
        assert_eq!(result["model_prewarm"], json!("ready"));
        peer.await.unwrap();
    }
}

// The live question owns its own cancellable socket, independent of drafts/archive jobs.
struct LiveQuestionGuard { state:AppState, identity:String }
impl Drop for LiveQuestionGuard {
    fn drop(&mut self) {
        let mut slot=self.state.0.live_question_cancel.lock().unwrap();
        if slot.as_ref().is_some_and(|(id,_)|id==&self.identity) { *slot=None; }
    }
}
#[tauri::command]
pub(super) async fn ask_live(app:tauri::AppHandle,state:tauri::State<'_,AppState>,mut request:Value)->Result<Value,String>{
    let identity=request["request_id"].as_str().filter(|id|!id.is_empty()&&id.len()<=80&&id.bytes().all(|c|c.is_ascii_alphanumeric()||c==b'_'||c==b'-')).ok_or("회의 질문 요청 번호를 확인해 주세요.")?.to_owned();
    {
        let snapshot=state.0.snapshot.lock().unwrap();
        if !matches!(snapshot.phase.as_str(),"live"|"paused") || request["session_id"].as_str()!=snapshot.session_id.as_deref(){return Err("현재 연결된 회의에만 질문할 수 있습니다.".into());}
    }
    let (cancel_tx,cancel_rx)=tokio::sync::oneshot::channel();
    {
        let mut slot=state.0.live_question_cancel.lock().unwrap();
        if slot.as_ref().is_some_and(|(id,_)|id==&identity){return Err("같은 회의 질문이 이미 진행 중입니다.".into());}
        if let Some((_,previous))=slot.take(){let _=previous.send(());}
        *slot=Some((identity.clone(),cancel_tx));
    }
    let _guard=LiveQuestionGuard{state:state.inner().clone(),identity};
    let endpoint=state.0.settings.lock().unwrap().endpoint.clone();
    request["op"]=json!("ask_live");
    let token=tokio::task::spawn_blocking(||credential()?.get_password().map_err(|_|"설정에서 서버 토큰을 키체인에 저장해 주세요.".to_owned())).await.map_err(|_|"키체인에 접근하지 못했습니다.".to_owned())??;
    let emit=|value:Value| {let _=app.emit("live-question-state",value);};
    tokio::select! {
        biased;
        _=cancel_rx=>Err("회의 질문을 취소했습니다.".into()),
        result=request_with_progress(&endpoint,&token,request,Some(&emit))=>result.map_err(String::from),
    }
}
#[tauri::command]
pub(super) fn cancel_live_question(state:tauri::State<AppState>,request_id:String){
    let mut slot=state.0.live_question_cancel.lock().unwrap();
    if slot.as_ref().is_some_and(|(id,_)|id==&request_id){if let Some((_,cancel))=slot.take(){let _=cancel.send(());}}
}

async fn fetch_healthz(endpoint: &str) -> Option<Value> {
    use tokio::io::{AsyncReadExt, AsyncWriteExt};
    let url = url::Url::parse(endpoint).ok()?;
    if url.scheme() != "ws" {
        return None;
    }
    let host = url.host_str()?.trim_matches(|c| c == '[' || c == ']');
    let port = url.port().unwrap_or(80);
    let prefix = url.path().trim_end_matches('/').strip_suffix("/ws")?;
    let path = format!("{prefix}/healthz");
    let mut stream = tokio::time::timeout(
        Duration::from_secs(2),
        tokio::net::TcpStream::connect((host, port)),
    )
    .await
    .ok()?
    .ok()?;
    let req = format!(
        "GET {path} HTTP/1.1\r\nHost: {host}:{port}\r\nConnection: close\r\n\r\n"
    );
    tokio::time::timeout(Duration::from_secs(2), stream.write_all(req.as_bytes()))
        .await
        .ok()?
        .ok()?;
    let mut buf = Vec::with_capacity(2048);
    let mut limited = stream.take(16 * 1024);
    tokio::time::timeout(Duration::from_secs(2), limited.read_to_end(&mut buf))
        .await
        .ok()?
        .ok()?;
    let text = std::str::from_utf8(&buf).ok()?;
    let (_, body) = text.split_once("\r\n\r\n")?;
    serde_json::from_str::<Value>(body.trim()).ok()
}

pub(super) async fn probe_server_connection(endpoint: &str, token: &str) -> Result<Value, String> {
    if token.trim().is_empty() {
        return Err("서버 토큰을 먼저 입력하거나 가져와 주세요.".into());
    }
    let started = std::time::Instant::now();
    let response = request_with_token(endpoint, token.trim(), json!({"op": "capabilities"})).await?;
    let latency_ms = started.elapsed().as_millis().min(u128::from(u64::MAX)) as u64;
    let has_inline_health = response.get("loaded_models").is_some();
    let health = if has_inline_health {
        None
    } else {
        fetch_healthz(endpoint).await
    };
    let loaded_models = response
        .get("loaded_models")
        .or_else(|| health.as_ref().and_then(|h| h.get("loaded_models")))
        .cloned()
        .unwrap_or_else(|| json!([]));
    let unavailable_models = response
        .get("unavailable_models")
        .or_else(|| health.as_ref().and_then(|h| h.get("unavailable_models")))
        .cloned()
        .unwrap_or_else(|| json!([]));
    let model_prewarm = response
        .get("model_prewarm")
        .or_else(|| health.as_ref().and_then(|h| h.get("model_prewarm")))
        .cloned()
        .unwrap_or(Value::Null);
    Ok(json!({
        "ok": true,
        "latency_ms": latency_ms,
        "api_version": response.get("api_version").cloned().unwrap_or(Value::Null),
        "loaded_models": loaded_models,
        "unavailable_models": unavailable_models,
        "model_prewarm": model_prewarm,
        "active_sessions": response.get("active_sessions").cloned().unwrap_or(Value::Null),
        "max_sessions": response.get("max_sessions").cloned().unwrap_or(Value::Null),
        "llm_backend": response.get("llm_backend").cloned().unwrap_or(Value::Null),
    }))
}

#[tauri::command]
pub(super) async fn test_server_connection(
    endpoint: String,
    token: Option<String>,
) -> Result<Value, String> {
    let resolved = match token.map(|value| value.trim().to_owned()).filter(|value| !value.is_empty()) {
        Some(value) => value,
        None => tokio::task::spawn_blocking(|| {
            credential()?
                .get_password()
                .map_err(|_| "서버 토큰을 먼저 입력하거나 가져와 주세요.".to_owned())
        })
        .await
        .map_err(|_| "키체인에 접근하지 못했습니다.".to_owned())??,
    };
    probe_server_connection(&endpoint, &resolved).await
}
