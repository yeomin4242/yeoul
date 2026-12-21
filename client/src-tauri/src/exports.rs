//! The webview supplies content; only the native Save panel chooses a destination.
use serde::{Deserialize, Serialize};
use std::io::Write;
use std::path::Path;
use std::sync::atomic::{AtomicBool, Ordering};
use tauri_plugin_dialog::DialogExt;

const MAX_BYTES: usize = 16 * 1024 * 1024;
static BUSY: AtomicBool = AtomicBool::new(false);
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(super) struct ExportDocument {
    filename: String,
    extension: String,
    content: String,
}
#[derive(Serialize)]
pub(super) struct ExportResult { saved: bool, filename: Option<String> }
struct ExportGuard;
impl Drop for ExportGuard { fn drop(&mut self) { BUSY.store(false, Ordering::Release); } }
fn validate(document: &ExportDocument) -> Result<(), String> {
    if !["md", "txt", "json", "csv", "srt", "vtt"].contains(&document.extension.as_str())
        || document.filename.len() > 240
        || document.filename.chars().any(|c| c.is_control() || ['/', '\\', ':'].contains(&c))
        || document.filename.starts_with('.')
        || !document.filename.ends_with(&format!(".{}", document.extension)) {
        return Err("파일 이름과 형식을 확인해 주세요.".into());
    }
    if document.content.is_empty() || document.content.len() > MAX_BYTES {
        return Err("내보내기 파일은 16MiB 이내여야 합니다.".into());
    }
    Ok(())
}
fn write_export(path: &Path, content: &[u8]) -> Result<(), String> {
    use std::os::unix::fs::OpenOptionsExt;
    let parent = path.parent().ok_or("저장 위치를 확인해 주세요.")?;
    let nonce = std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH)
        .map_err(|_| "저장 시간을 확인하지 못했습니다.")?.as_nanos();
    let temp = parent.join(format!(".yeoul-export-{}-{nonce}.tmp", std::process::id()));
    let mut file = std::fs::OpenOptions::new().write(true).create_new(true).mode(0o600)
        .open(&temp).map_err(|_| "저장 위치에 파일을 만들지 못했습니다.".to_owned())?;
    let result = (|| {
        file.write_all(content)?;
        file.sync_all()?;
        drop(file);
        std::fs::rename(&temp, path)
    })();
    if result.is_err() {
        let _ = std::fs::remove_file(&temp);
        return Err("파일을 저장하지 못했습니다. 위치와 여유 공간을 확인해 주세요.".into());
    }
    Ok(())
}
#[tauri::command]
pub(super) async fn save_meeting_export(app: tauri::AppHandle, document: ExportDocument) -> Result<ExportResult, String> {
    validate(&document)?;
    if BUSY.swap(true, Ordering::AcqRel) { return Err("내보내기 저장 창이 이미 열려 있습니다.".into()); }
    let _guard = ExportGuard;
    let (tx, rx) = tokio::sync::oneshot::channel();
    app.dialog().file().set_title("회의 기록 내보내기")
        .set_file_name(&document.filename).add_filter("회의 기록", &[document.extension.as_str()])
        .save_file(move |path| { let _ = tx.send(path); });
    let Some(file) = rx.await.map_err(|_| "저장 창이 닫혔습니다. 다시 시도해 주세요.")? else {
        return Ok(ExportResult { saved: false, filename: None });
    };
    let mut path = file.into_path().map_err(|_| "이 Mac의 파일 위치를 선택해 주세요.")?;
    if path.extension().is_none() { path.set_extension(&document.extension); }
    if !path.extension().and_then(|e| e.to_str()).is_some_and(|e| e.eq_ignore_ascii_case(&document.extension)) {
        return Err("선택한 형식과 파일 확장자가 다릅니다. 다시 저장해 주세요.".into());
    }
    let filename = path.file_name().map(|n| n.to_string_lossy().into_owned());
    tokio::task::spawn_blocking(move || write_export(&path, document.content.as_bytes())).await
        .map_err(|_| "내보내기 저장 작업을 완료하지 못했습니다.")??;
    Ok(ExportResult { saved: true, filename })
}
#[cfg(test)]
mod tests {
    use super::*;
    fn document() -> ExportDocument { ExportDocument { filename: "회의.json".into(), extension: "json".into(), content: "{\"text\":\"ខ្មែរ বাংলা\"}".into() } }
    #[test]
    fn rejects_paths_extensions_controls_and_oversized_content() {
        assert!(validate(&document()).is_ok());
        for (name, ext) in [("회의.srt", "srt"), ("회의.vtt", "vtt")] {
            assert!(validate(&ExportDocument { filename: name.into(), extension: ext.into(), content: "WEBVTT\n".into() }).is_ok());
        }
        for name in ["../회의.json", "회의/기록.json", "회의\\기록.json", "회의\n.json", ".json", "회의.txt"] {
            let mut d=document();d.filename=name.into();assert!(validate(&d).is_err(),"{name}");
        }
        let mut d=document();d.filename="가".repeat(80)+".json";assert!(validate(&d).is_err());
        let mut d=document();d.content="x".repeat(MAX_BYTES+1);assert!(validate(&d).is_err());
        let mut d=document();d.extension="html".into();assert!(validate(&d).is_err());
    }
    #[test]
    fn writes_exact_utf8_atomically_with_private_permissions_and_cleans_failed_temp() {
        use std::os::unix::fs::PermissionsExt;
        let folder=std::env::temp_dir().join(format!("yeoul-export-test-{}-{}",std::process::id(),std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).unwrap().as_nanos()));
        std::fs::create_dir(&folder).unwrap();let path=folder.join("meeting.json");
        write_export(&path,document().content.as_bytes()).unwrap();assert_eq!(std::fs::read(&path).unwrap(),document().content.as_bytes());
        assert_eq!(std::fs::metadata(&path).unwrap().permissions().mode()&0o777,0o600);
        write_export(&path,b"new content").unwrap();assert_eq!(std::fs::read(&path).unwrap(),b"new content");
        let directory=folder.join("existing");std::fs::create_dir(&directory).unwrap();assert!(write_export(&directory,b"cannot replace directory").is_err());
        assert!(!std::fs::read_dir(&folder).unwrap().any(|p|p.unwrap().file_name().to_string_lossy().ends_with(".tmp")));
        std::fs::remove_dir_all(folder).unwrap();
    }
}
