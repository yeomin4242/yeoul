//! User-selected whole-archive files. Raw archive data never enters the webview.
use super::*;
use sha2::{Digest, Sha256};
use std::os::unix::fs::OpenOptionsExt;
use std::{
    fs::{File, OpenOptions},
    io::{Read, Seek, SeekFrom, Write},
    path::{Path, PathBuf},
};
use tauri_plugin_dialog::DialogExt;
type Socket =
    tokio_tungstenite::WebSocketStream<tokio_tungstenite::MaybeTlsStream<tokio::net::TcpStream>>;
const MAGIC: &[u8; 8] = b"YEOULBK1";
const CHUNK: usize = 256 * 1024;
const MAX_BYTES: u64 = 32 * 1024 * 1024 * 1024;
struct BusyGuard(AppState);
impl Drop for BusyGuard {
    fn drop(&mut self) {
        *self.0 .0.notes_cancel.lock().unwrap() = None;
        self.0 .0.notes_busy.store(false, Ordering::Release);
    }
}
struct Temporary(PathBuf);
impl Drop for Temporary {
    fn drop(&mut self) {
        let _ = std::fs::remove_file(&self.0);
    }
}
fn manifest(value: &Value) -> Result<(), String> {
    if value["format"] != "yeoul.archive-backup"
        || value["version"] != 1
        || !value["bytes"]
            .as_u64()
            .is_some_and(|s| s > 0 && s <= MAX_BYTES)
        || !value["sha256"].as_str().is_some_and(|s| {
            s.len() == 64
                && s.bytes()
                    .all(|c| c.is_ascii_digit() || (b'a'..=b'f').contains(&c))
        })
    {
        return Err("여울 보관함 백업의 형식과 용량을 확인해 주세요.".into());
    }
    Ok(())
}
fn read_header(file: &mut File) -> Result<(Value, u64), String> {
    let mut header = [0u8; 16];
    file.read_exact(&mut header)
        .map_err(|_| "백업 파일의 머리말을 읽지 못했습니다.")?;
    if &header[..8] != MAGIC {
        return Err("여울 보관함 백업 파일이 아닙니다.".into());
    }
    let size = u64::from_be_bytes(header[8..].try_into().unwrap());
    if size == 0 || size > 65536 {
        return Err("백업 설명이 너무 큽니다.".into());
    }
    let mut data = vec![0; size as usize];
    file.read_exact(&mut data)
        .map_err(|_| "백업 설명을 읽지 못했습니다.")?;
    let value: Value =
        serde_json::from_slice(&data).map_err(|_| "백업 설명 형식이 잘못됐습니다.")?;
    manifest(&value)?;
    if file
        .metadata()
        .map_err(|_| "백업 크기를 읽지 못했습니다.")?
        .len()
        != 16 + size + value["bytes"].as_u64().unwrap()
    {
        return Err("백업 파일의 길이가 올바르지 않습니다.".into());
    }
    Ok((value, 16 + size))
}
async fn socket(endpoint: &str, token: &str) -> Result<Socket, String> {
    let mut request = library::library_endpoint(endpoint)?
        .into_client_request()
        .map_err(|_| "서버 주소를 확인해 주세요.")?;
    request.headers_mut().insert(
        "Authorization",
        HeaderValue::from_str(&format!("Bearer {token}"))
            .map_err(|_| "인증 정보를 읽지 못했습니다.")?,
    );
    let config = tokio_tungstenite::tungstenite::protocol::WebSocketConfig::default()
        .max_message_size(Some(1024 * 1024));
    let (socket, _) = tokio::time::timeout(
        Duration::from_secs(15),
        tokio_tungstenite::connect_async_with_config(request, Some(config), false),
    )
    .await
    .map_err(|_| "백업 서버 연결 시간이 초과됐습니다.")?
    .map_err(|_| "백업 서버에 연결하지 못했습니다.")?;
    Ok(socket)
}
async fn json_frame(socket: &mut Socket, request_id:&str) -> Result<Value, String> {
    loop {
        match tokio::time::timeout(Duration::from_secs(300), socket.next())
            .await
            .map_err(|_| "백업 응답이 지연되고 있습니다.")?
        {
            Some(Ok(Message::Text(text))) => {
                let v: Value =
                    serde_json::from_str(&text).map_err(|_| "백업 응답을 읽지 못했습니다.")?;
                api_protocol::verify(&v,request_id).map_err(String::from)?;
                if v["ok"] == false {
                    return Err(v["error"]
                        .as_str()
                        .unwrap_or("백업 작업에 실패했습니다.")
                        .into());
                }
                return Ok(v);
            }
            Some(Ok(Message::Ping(data))) => {
                socket
                    .send(Message::Pong(data))
                    .await
                    .map_err(|_| "백업 연결이 끊겼습니다.")?;
            }
            Some(Ok(Message::Pong(_))) => {}
            _ => return Err("백업 연결이 끊겼습니다.".into()),
        }
    }
}
fn progress(app: Option<&tauri::AppHandle>, id: &str, phase: &str, done: u64, total: u64) {
    if let Some(app) = app {
        let _ = app.emit(
            "archive-backup-progress",
            json!({"request_id":id,"phase":phase,"completed":done,"total":total}),
        );
    }
}
async fn download(
    app: Option<&tauri::AppHandle>,
    endpoint: &str,
    token: &str,
    id: &str,
    path: &Path,
) -> Result<Value, String> {
    let parent = path.parent().ok_or("저장 위치를 확인해 주세요.")?;
    let temp = Temporary(parent.join(format!(".yeoul-backup-{}-{}.tmp", std::process::id(), id)));
    let mut file = OpenOptions::new()
        .write(true)
        .create_new(true)
        .mode(0o600)
        .open(&temp.0)
        .map_err(|_| "저장 위치에 백업을 만들지 못했습니다.")?;
    let mut ws = socket(endpoint, token).await?;
    ws.send(Message::Text(
        json!({"op":"backup_export","api_version":api_protocol::version(),"request_id":id}).to_string().into(),
    ))
    .await
    .map_err(|_| "백업 요청을 보내지 못했습니다.")?;
    let first = json_frame(&mut ws,id).await?;
    if first["type"] != "backup.manifest" {
        return Err("백업 설명이 먼저 오지 않았습니다.".into());
    }
    let meta = &first["manifest"];
    manifest(meta)?;
    let bytes = serde_json::to_vec(meta).map_err(|_| "백업 설명을 저장하지 못했습니다.")?;
    if bytes.len() > 65536 {
        return Err("백업 설명이 너무 큽니다.".into());
    }
    file.write_all(MAGIC)
        .and_then(|_| file.write_all(&(bytes.len() as u64).to_be_bytes()))
        .and_then(|_| file.write_all(&bytes))
        .map_err(|_| "백업을 저장할 공간을 확인해 주세요.")?;
    let total = meta["bytes"].as_u64().unwrap();
    let mut done = 0;
    let mut hash = Sha256::new();
    let mut last = 0;
    while done < total {
        match tokio::time::timeout(Duration::from_secs(30), ws.next())
            .await
            .map_err(|_| "백업 전송이 지연됐습니다.")?
        {
            Some(Ok(Message::Binary(data))) => {
                if data.is_empty() || data.len() > CHUNK || done + data.len() as u64 > total {
                    return Err("백업 조각 크기가 올바르지 않습니다.".into());
                }
                file.write_all(&data)
                    .map_err(|_| "백업을 저장할 공간을 확인해 주세요.")?;
                hash.update(&data);
                done += data.len() as u64;
                if done - last >= 1024 * 1024 || done == total {
                    progress(app, id, "downloading", done, total);
                    last = done;
                }
            }
            Some(Ok(Message::Ping(data))) => {
                ws.send(Message::Pong(data))
                    .await
                    .map_err(|_| "백업 연결이 끊겼습니다.")?;
            }
            Some(Ok(Message::Pong(_))) => {}
            _ => return Err("백업 전송이 끝나기 전에 연결이 끊겼습니다.".into()),
        }
    }
    let end = json_frame(&mut ws,id).await?;
    if hex_lower(hash.finalize()) != meta["sha256"].as_str().unwrap()
        || end["ok"] != true
        || end["result"]["sha256"] != meta["sha256"]
    {
        return Err("백업 무결성을 확인하지 못했습니다. 다시 저장해 주세요.".into());
    }
    file.sync_all()
        .map_err(|_| "백업 파일 저장을 완료하지 못했습니다.")?;
    drop(file);
    std::fs::rename(&temp.0, path).map_err(|_| "백업 파일을 옮기지 못했습니다.")?;
    Ok(
        json!({"saved":true,"filename":path.file_name().map(|s|s.to_string_lossy().into_owned()),"manifest":meta}),
    )
}
async fn upload(
    app: Option<&tauri::AppHandle>,
    endpoint: &str,
    token: &str,
    id: &str,
    path: &Path,
) -> Result<Value, String> {
    let mut file = File::open(path).map_err(|_| "선택한 백업을 열지 못했습니다.")?;
    let (meta, offset) = read_header(&mut file)?;
    let mut ws = socket(endpoint, token).await?;
    ws.send(Message::Text(
        json!({"op":"backup_inspect","manifest":meta,"api_version":api_protocol::version(),"request_id":id})
            .to_string()
            .into(),
    ))
    .await
    .map_err(|_| "복구 검토를 요청하지 못했습니다.")?;
    if json_frame(&mut ws,id).await?["type"] != "backup.ready" {
        return Err("서버가 백업 전송을 준비하지 못했습니다.".into());
    }
    file.seek(SeekFrom::Start(offset))
        .map_err(|_| "백업 내용을 읽지 못했습니다.")?;
    let total = meta["bytes"].as_u64().unwrap();
    let (mut sink, mut incoming) = ws.split();
    let sending = async {
        let (mut done, mut last) = (0, 0);
        let mut hash = Sha256::new();
        let mut data = vec![0; CHUNK];
        while done < total {
            let size = std::cmp::min(CHUNK as u64, total - done) as usize;
            file.read_exact(&mut data[..size])
                .map_err(|_| "백업 파일 읽기가 중단됐습니다.")?;
            hash.update(&data[..size]);
            sink.send(Message::Binary(data[..size].to_vec().into()))
                .await
                .map_err(|_| "백업 전송이 중단됐습니다.")?;
            done += size as u64;
            if done - last >= 1024 * 1024 || done == total {
                progress(app, id, "uploading", done, total);
                last = done;
                tokio::task::yield_now().await;
            }
        }
        if hex_lower(hash.finalize()) != meta["sha256"].as_str().unwrap() {
            return Err("선택한 백업이 변경되거나 손상됐습니다.".to_owned());
        }
        progress(app, id, "checking", total, total);
        Ok(())
    };
    // Read during upload as well: tungstenite queues and flushes the automatic Pong
    // on its next read, so long transfers keep the authenticated connection alive.
    let receiving = async {
        loop {
            match tokio::time::timeout(Duration::from_secs(300), incoming.next())
                .await
                .map_err(|_| "백업 검토 응답이 지연됐습니다.")?
            {
                Some(Ok(Message::Text(text))) => {
                    let value: Value = serde_json::from_str(&text)
                        .map_err(|_| "백업 검토 응답을 읽지 못했습니다.")?;
                    api_protocol::verify(&value,id).map_err(String::from)?;
                    if value["ok"] != true {
                        return Err(value["error"]
                            .as_str()
                            .unwrap_or("백업 검토에 실패했습니다.")
                            .to_owned());
                    }
                    break Ok(value);
                }
                Some(Ok(Message::Ping(_) | Message::Pong(_))) => {}
                _ => break Err("백업 검토 연결이 끊겼습니다.".to_owned()),
            }
        }
    };
    let (_, response) = tokio::try_join!(sending, receiving)?;

    Ok(
        json!({"filename":path.file_name().map(|s|s.to_string_lossy().into_owned()),"preview":response["result"]}),
    )
}
#[tauri::command]
pub(super) async fn archive_backup(
    app: tauri::AppHandle,
    state: tauri::State<'_, AppState>,
    action: String,
    request_id: String,
    restore_token: Option<String>,
    recovery_id: Option<String>,
    confirmed: Option<bool>,
    selection: Option<Value>,
    filters: Option<Value>,
    offset: Option<u64>,
    page_size: Option<u64>,
    review_token: Option<String>,
) -> Result<Value, String> {
    if ![
        "export",
        "inspect",
        "restore",
        "discard",
        "recoveries",
        "review_recovery",
        "status",
        "merge_list",
        "merge_preview",
        "merge",
    ]
    .contains(&action.as_str())
        || request_id.is_empty()
        || request_id.len() > 80
        || !request_id
            .bytes()
            .all(|c| c.is_ascii_alphanumeric() || c == b'-' || c == b'_')
    {
        return Err("백업 요청을 확인해 주세요.".into());
    }
    let gated = ["export", "inspect", "restore", "review_recovery", "merge_list", "merge_preview", "merge"].contains(&action.as_str());
    let mut cancel = None;
    let _guard = if gated {
        if state.0.notes_busy.swap(true, Ordering::AcqRel) {
            return Err("다른 AI 또는 백업 작업을 마친 뒤 시도해 주세요.".into());
        }
        let guard = BusyGuard(state.inner().clone());
        if state.0.busy.load(Ordering::Acquire) {
            return Err("회의를 종료한 뒤 백업·복구해 주세요.".into());
        }
        if action != "restore" && action != "merge" {
            let (tx, rx) = tokio::sync::oneshot::channel();
            *state.0.notes_cancel.lock().unwrap() = Some((request_id.clone(), tx));
            cancel = Some(rx);
        }
        Some(guard)
    } else {
        None
    };
    let endpoint = state.0.settings.lock().unwrap().endpoint.clone();
    let token = tokio::task::spawn_blocking(|| {
        credential()?
            .get_password()
            .map_err(|_| "설정에서 서버 인증 정보를 확인해 주세요.".to_owned())
    })
    .await
    .map_err(|_| "키체인 접근을 완료하지 못했습니다.")??;
    let run = async {
        match action.as_str() {
            "export" => {
                let (tx, rx) = tokio::sync::oneshot::channel();
                app.dialog()
                    .file()
                    .set_title("전체 보관함 백업 저장")
                    .set_file_name("Yeoul-archive.yeoulbackup")
                    .add_filter("여울 보관함 백업", &["yeoulbackup"])
                    .save_file(move |p| {
                        let _ = tx.send(p);
                    });
                let Some(file) = rx.await.map_err(|_| "저장 창을 확인해 주세요.")? else {
                    return Ok(json!({"saved":false}));
                };
                let mut path = file
                    .into_path()
                    .map_err(|_| "이 Mac의 저장 위치를 선택해 주세요.")?;
                if path.extension().is_none() {
                    path.set_extension("yeoulbackup");
                }
                if !path
                    .extension()
                    .is_some_and(|s| s.eq_ignore_ascii_case("yeoulbackup"))
                {
                    return Err(".yeoulbackup 확장자로 저장해 주세요.".into());
                }
                download(Some(&app), &endpoint, &token, &request_id, &path).await
            }
            "inspect" => {
                let (tx, rx) = tokio::sync::oneshot::channel();
                app.dialog()
                    .file()
                    .set_title("복구할 여울 백업 선택")
                    .add_filter("여울 보관함 백업", &["yeoulbackup"])
                    .pick_file(move |p| {
                        let _ = tx.send(p);
                    });
                let Some(file) = rx.await.map_err(|_| "파일 선택 창을 확인해 주세요.")?
                else {
                    return Ok(json!({"selected":false}));
                };
                let path = file
                    .into_path()
                    .map_err(|_| "이 Mac의 파일을 선택해 주세요.")?;
                upload(Some(&app), &endpoint, &token, &request_id, &path).await
            }
            "restore" | "merge" => {
                if confirmed != Some(true) {
                    return Err("복구 내용을 먼저 확인해 주세요.".into());
                }
                let payload = if action=="merge" {json!({"op":"backup_merge","request_id":request_id,"restore_token":restore_token,"review_token":review_token,"confirmed":true})} else {json!({"op":"backup_restore","request_id":request_id,"restore_token":restore_token,"confirmed":true})};
                // Commit is atomic and cannot be abandoned on window close. If the reply is
                // lost, query the same operation ID before claiming success or offering retry.
                match library::request_with_token(&endpoint, &token, payload).await {
                    Ok(v) => Ok(v),
                    Err(original) => {
                        match library::request_with_token(&endpoint,&token,json!({"op":"backup_status","request_id":request_id})).await{Ok(v)if v["state"]=="done"=>Ok(v),_=>Err(format!("복구 결과를 확인하지 못했습니다. 보관함과 복구 전 사본을 확인해 주세요. {original}"))}
                    }
                }
            }
            _ => {
                let op = match action.as_str() {
                    "discard" => "backup_discard",
                    "recoveries" => "backup_recoveries",
                    "review_recovery" => "backup_review_recovery",
                    "merge_list" => "backup_merge_catalog",
                    "merge_preview" => "backup_merge_preview",
                    _ => "backup_status",
                };
                library::request_with_token(&endpoint,&token,json!({"op":op,"request_id":request_id,"restore_token":restore_token,"recovery_id":recovery_id,"selection":selection,"filters":filters,"offset":offset.unwrap_or(0),"page_size":page_size.unwrap_or(50)})).await
            }
        }
    };
    if let Some(mut cancel) = cancel {
        tokio::select! {result=run=>result,_=&mut cancel=>Ok(json!({"cancelled":true}))}
    } else {
        run.await
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use tokio::net::TcpListener;
    use tokio_tungstenite::accept_hdr_async;
    fn temp(name: &str) -> PathBuf {
        let stamp = std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .unwrap()
            .as_nanos();
        let p = std::env::temp_dir().join(format!("yeoul-backup-{stamp}-{name}"));
        std::fs::create_dir_all(&p).unwrap();
        p
    }
    fn meta(bytes: &[u8]) -> Value {
        json!({"format":"yeoul.archive-backup","version":1,"created_at":1,"bytes":bytes.len(),"sha256":hex_lower(Sha256::digest(bytes)),"counts":{"meetings":1},"schema":"test"})
    }
    #[test]
    fn header_rejects_bad_magic_lengths_and_hash_shapes() {
        let root = temp("header");
        let path = root.join("input.yeoulbackup");
        let data = b"SQLite format 3\0test";
        let m = meta(data);
        let json = serde_json::to_vec(&m).unwrap();
        let mut f = File::create(&path).unwrap();
        f.write_all(MAGIC).unwrap();
        f.write_all(&(json.len() as u64).to_be_bytes()).unwrap();
        f.write_all(&json).unwrap();
        f.write_all(data).unwrap();
        drop(f);
        let (v, offset) = read_header(&mut File::open(&path).unwrap()).unwrap();
        assert_eq!(v, m);
        assert_eq!(offset, 16 + json.len() as u64);
        OpenOptions::new()
            .write(true)
            .open(&path)
            .unwrap()
            .set_len(16)
            .unwrap();
        assert!(read_header(&mut File::open(&path).unwrap()).is_err());
        assert!(manifest(
            &json!({"format":"yeoul.archive-backup","version":1,"bytes":1,"sha256":"bad"})
        )
        .is_err());
        std::fs::remove_dir_all(root).unwrap();
    }
    async fn server(data: Vec<u8>, corrupt: bool) -> (String, tokio::task::JoinHandle<()>) {
        let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
        let endpoint = format!("ws://{}/ws", listener.local_addr().unwrap());
        let task = tokio::spawn(async move {
            let (stream, _) = listener.accept().await.unwrap();
            let mut ws = accept_hdr_async(
                stream,
                |r: &tokio_tungstenite::tungstenite::handshake::server::Request, v| {
                    assert_eq!(r.uri().path(), "/library");
                    assert_eq!(r.headers()["Authorization"], "Bearer private-test-token");
                    Ok(v)
                },
            )
            .await
            .unwrap();
            let r: Value =
                serde_json::from_str(ws.next().await.unwrap().unwrap().to_text().unwrap()).unwrap();
            let mut m = meta(&data);
            if corrupt {
                m["sha256"] = json!("0".repeat(64));
            }
            if r["op"] == "backup_export" {
                ws.send(Message::Text(
                    json!({"type":"backup.manifest","manifest":m})
                        .to_string()
                        .into(),
                ))
                .await
                .unwrap();
                for chunk in data.chunks(CHUNK) {
                    if ws
                        .send(Message::Binary(chunk.to_vec().into()))
                        .await
                        .is_err()
                    {
                        return;
                    }
                }
                let _ = ws
                    .send(Message::Text(
                        json!({"ok":true,"result":{"saved":true,"sha256":m["sha256"]}})
                            .to_string()
                            .into(),
                    ))
                    .await;
            } else {
                assert_eq!(r["op"], "backup_inspect");
                assert_eq!(r["manifest"], m);
                ws.send(Message::Text(
                    json!({"type":"backup.ready"}).to_string().into(),
                ))
                .await
                .unwrap();
                ws.send(Message::Ping(vec![42].into())).await.unwrap();
                let mut pong = false;
                let mut out = Vec::new();
                while out.len() < data.len() {
                    match ws.next().await.unwrap().unwrap() {
                        Message::Binary(chunk) => {
                            assert!(chunk.len() <= CHUNK);
                            out.extend_from_slice(&chunk);
                            if out.len() > data.len() / 2 {
                                assert!(pong, "Upload must answer Ping before it finishes");
                            }
                        }
                        Message::Pong(_) => {
                            pong = true;
                        }
                        _ => panic!("unexpected frame"),
                    }
                }
                assert_eq!(out, data);
                ws.send(Message::Text(json!({"ok":true,"result":{"restore_token":"reviewed","incoming":m,"current":{}}}).to_string().into())).await.unwrap();
            }
        });
        (endpoint, task)
    }
    #[tokio::test]
    async fn streams_more_than_text_export_limit_and_roundtrips_without_webview_content() {
        let root = temp("roundtrip");
        let path = root.join("archive.yeoulbackup");
        let payload = vec![7u8; 17 * 1024 * 1024];
        let (endpoint, task) = server(payload.clone(), false).await;
        let result = download(
            None,
            &endpoint,
            "private-test-token",
            "download-test",
            &path,
        )
        .await
        .unwrap();
        assert_eq!(result["manifest"]["bytes"], payload.len());
        task.await.unwrap();
        let (endpoint, task) = server(payload, false).await;
        let result = upload(None, &endpoint, "private-test-token", "upload-test", &path)
            .await
            .unwrap();
        assert_eq!(result["preview"]["restore_token"], "reviewed");
        task.await.unwrap();
        std::fs::remove_dir_all(root).unwrap();
    }
    #[tokio::test]
    async fn a_failed_checksum_preserves_the_previous_destination_and_removes_partial_files() {
        let root = temp("failed");
        let path = root.join("archive.yeoulbackup");
        std::fs::write(&path, b"previous backup").unwrap();
        let (endpoint, task) = server(vec![8; CHUNK + 1], true).await;
        assert!(
            download(None, &endpoint, "private-test-token", "failed-test", &path)
                .await
                .is_err()
        );
        task.await.unwrap();
        assert_eq!(std::fs::read(&path).unwrap(), b"previous backup");
        assert_eq!(std::fs::read_dir(&root).unwrap().count(), 1);
        std::fs::remove_dir_all(root).unwrap();
    }
}
