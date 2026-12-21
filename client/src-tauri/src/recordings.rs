//! Stream authenticated WAV exports to the native user-selected destination.
use super::*;
use sha2::{Digest, Sha256};
use std::io::Write;
use std::os::unix::fs::OpenOptionsExt;
use std::path::{Path, PathBuf};
use tauri_plugin_dialog::DialogExt;
static BUSY: AtomicBool = AtomicBool::new(false);
struct Guard;
impl Drop for Guard { fn drop(&mut self) { BUSY.store(false, Ordering::Release); } }
struct Temporary(PathBuf);
impl Drop for Temporary { fn drop(&mut self) { let _ = std::fs::remove_file(&self.0); } }

async fn download(endpoint:&str,token:&str,meeting:&str,track:&str,path:&Path)->Result<(),String>{
    let nonce=std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).map_err(|_|"저장 시간을 확인해 주세요.")?.as_nanos();
    let temporary=Temporary(path.parent().ok_or("저장 위치를 확인해 주세요.")?.join(format!(".yeoul-audio-{}-{nonce}.tmp",std::process::id())));
    let mut file=std::fs::OpenOptions::new().write(true).create_new(true).mode(0o600).open(&temporary.0).map_err(|_|"음성 파일을 만들지 못했습니다.")?;
    let mut request=library::library_endpoint(endpoint)?.into_client_request().map_err(|_|"서버 주소를 확인해 주세요.")?;
    request.headers_mut().insert("Authorization",format!("Bearer {token}").parse().map_err(|_|"인증 정보를 확인해 주세요.")?);
    let (mut socket,_)=tokio::time::timeout(Duration::from_secs(10),connect_async(request)).await.map_err(|_|"음성 서버 연결 시간이 초과됐습니다.")?.map_err(|_|"음성 서버에 연결하지 못했습니다.")?;
    let payload=api_protocol::decorate(json!({"op":"audio_export","meeting_id":meeting,"track_id":track}));let request_id=payload["request_id"].as_str().unwrap().to_owned();
    socket.send(Message::Text(payload.to_string().into())).await.map_err(|_|"음성을 요청하지 못했습니다.")?;
    let mut total=None;let mut received=0u64;let mut hash=Sha256::new();
    loop {
        let next=tokio::time::timeout(Duration::from_secs(25),socket.next()).await.map_err(|_|"음성 전송이 지연됐습니다. 다시 저장해 주세요.")?;
        match next {
            Some(Ok(Message::Text(text)))=>{
                let value:Value=serde_json::from_str(&text).map_err(|_|"음성 응답 형식이 다릅니다.")?;
                api_protocol::verify(&value,&request_id).map_err(String::from)?;
                if value["type"]=="audio.export" && total.is_none() {
                    total=value["bytes"].as_u64().filter(|n|*n>=44&&*n<=1024*1024*1024+44);
                    if total.is_none(){return Err("음성 파일 크기를 확인해 주세요.".into());}
                } else if value["ok"]==true && total==Some(received) && value["result"]["bytes"].as_u64()==Some(received) {
                    let digest=hex_lower(hash.finalize());
                    if value["result"]["sha256"].as_str()!=Some(digest.as_str()){return Err("음성 파일 무결성을 확인하지 못했습니다.".into());}
                    file.sync_all().map_err(|_|"음성 파일 저장을 완료하지 못했습니다.")?;drop(file);
                    std::fs::rename(&temporary.0,path).map_err(|_|"선택한 위치에 음성을 저장하지 못했습니다.")?;
                    return Ok(());
                } else {return Err(value["error"].as_str().unwrap_or("음성 전송이 완료되지 않았습니다.").to_owned());}
            },
            Some(Ok(Message::Binary(data)))=>{
                if data.len()>256*1024 || total.is_none() || received+data.len() as u64>total.unwrap(){return Err("음성 전송 크기가 다릅니다.".into());}
                if received==0 && (data.len()!=44 || &data[..4]!=b"RIFF" || &data[8..12]!=b"WAVE"){return Err("WAV 음성 형식이 다릅니다.".into());}
                file.write_all(&data).map_err(|_|"음성을 저장하지 못했습니다. 여유 공간을 확인해 주세요.")?;hash.update(&data);received+=data.len() as u64;
            },
            Some(Ok(Message::Ping(payload)))=>socket.send(Message::Pong(payload)).await.map_err(|_|"음성 연결이 끊겼습니다.")?,
            Some(Ok(Message::Pong(_)))=>{},
            _=>return Err("음성 전송이 중단됐습니다. 다시 저장해 주세요.".into())
        }
    }
}
#[tauri::command]
pub(super) async fn save_recording(app:tauri::AppHandle,state:tauri::State<'_,AppState>,meeting_id:String,track_id:String)->Result<Value,String>{
    if BUSY.swap(true,Ordering::AcqRel){return Err("음성 저장 창이 이미 열려 있습니다.".into());}let _guard=Guard;
    let settings=state.0.settings.lock().unwrap().clone();validate(&settings)?;
    let (tx,rx)=tokio::sync::oneshot::channel();
    app.dialog().file().set_title("회의 원본 음성 저장").set_file_name("Yeoul-audio.wav").add_filter("WAV 음성",&["wav"]).save_file(move|p|{let _=tx.send(p);});
    let Some(file)=rx.await.map_err(|_|"저장 창이 닫혔습니다.")? else{return Ok(json!({"saved":false}));};
    let mut path=file.into_path().map_err(|_|"이 Mac의 저장 위치를 선택해 주세요.")?;
    if path.extension().is_none(){path.set_extension("wav");}
    if !path.extension().and_then(|e|e.to_str()).is_some_and(|e|e.eq_ignore_ascii_case("wav")){return Err("WAV 확장자로 저장해 주세요.".into());}
    let token=tokio::task::spawn_blocking(||credential()?.get_password().map_err(|_|"설정의 서버 인증 정보를 확인해 주세요.".to_owned())).await.map_err(|_|"키체인 접근에 실패했습니다.")??;
    tokio::time::timeout(Duration::from_secs(1800),download(&settings.endpoint,&token,&meeting_id,&track_id,&path)).await.map_err(|_|"음성 저장 시간이 초과됐습니다.")??;
    Ok(json!({"saved":true,"filename":path.file_name().map(|n|n.to_string_lossy().into_owned())}))
}

#[cfg(test)]
mod tests {
    use super::*;
    use tokio::net::TcpListener;
    #[tokio::test]
    async fn streaming_export_verifies_hash_and_does_not_replace_destination_on_interruption(){
        let root=std::env::temp_dir().join(format!("yeoul-audio-test-{}",std::process::id()));std::fs::create_dir_all(&root).unwrap();
        let path=root.join("test.wav");
        for success in [true,false] {
            let listener=TcpListener::bind("127.0.0.1:0").await.unwrap();let port=listener.local_addr().unwrap().port();
            let mut wav=vec![0u8;44];wav[..4].copy_from_slice(b"RIFF");wav[8..12].copy_from_slice(b"WAVE");
            let expected=wav.clone();
            let server=tokio::spawn(async move {
                let (stream,_)=listener.accept().await.unwrap();let mut ws=tokio_tungstenite::accept_async(stream).await.unwrap();
                let request:Value=serde_json::from_str(ws.next().await.unwrap().unwrap().to_text().unwrap()).unwrap();assert_eq!(request["op"],"audio_export");
                ws.send(Message::Text(json!({"type":"audio.export","bytes":44}).to_string().into())).await.unwrap();
                ws.send(Message::Binary(wav.clone().into())).await.unwrap();
                if success{ws.send(Message::Text(json!({"ok":true,"result":{"bytes":44,"sha256":hex_lower(Sha256::digest(&wav))}}).to_string().into())).await.unwrap();}
            });
            std::fs::write(&path,b"original").unwrap();let result=download(&format!("ws://127.0.0.1:{port}/ws"),"test-token","m","s:mic",&path).await;
            server.await.unwrap();assert_eq!(result.is_ok(),success);
            assert_eq!(std::fs::read(&path).unwrap(),if success{expected}else{b"original".to_vec()});
            assert_eq!(std::fs::read_dir(&root).unwrap().count(),1);
        }
        std::fs::remove_dir_all(root).unwrap();
    }
}
