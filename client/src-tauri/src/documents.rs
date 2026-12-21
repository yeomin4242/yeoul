//! Local, user-selected reference files. Only an excerpt later enters settings.
use serde::{Deserialize, Serialize};
use std::{
    io::Read,
    path::{Path, PathBuf},
    process::Stdio,
    sync::{
        atomic::{AtomicBool, Ordering},
        Mutex,
    },
    time::Duration,
};
use tauri_plugin_dialog::DialogExt;
use tokio::{io::AsyncReadExt, sync::oneshot};
const MAX_FILE: u64 = 50 * 1024 * 1024;
const MAX_XML: u64 = 4 * 1024 * 1024;
const MAX_TEXT: usize = 200_000;
const MAX_RESPONSE: u64 = 2 * 1024 * 1024;
static BUSY: AtomicBool = AtomicBool::new(false);
static CANCEL: Mutex<Option<(String, oneshot::Sender<()>)>> = Mutex::new(None);
struct Guard(String);
impl Drop for Guard {
    fn drop(&mut self) {
        let mut c = CANCEL.lock().unwrap();
        if c.as_ref().is_some_and(|(id, _)| id == &self.0) {
            c.take();
        }
        BUSY.store(false, Ordering::Release);
    }
}
#[derive(Debug, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub(super) struct Page {
    index: usize,
    label: String,
    text: String,
    method: String,
}
#[derive(Debug, Serialize, Deserialize)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
struct Content {
    pages: Vec<Page>,
    page_count: usize,
    warnings: Vec<String>,
    characters: usize,
    truncated: bool,
    ocr_languages: Vec<String>,
}
#[derive(Debug, Serialize)]
#[serde(rename_all = "camelCase")]
pub(super) struct ImportedDocument {
    filename: String,
    format: String,
    #[serde(flatten)]
    content: Content,
}
fn file_kind(path: &Path) -> Result<String, String> {
    let kind = path
        .extension()
        .and_then(|s| s.to_str())
        .unwrap_or("")
        .to_ascii_lowercase();
    if !["pdf", "docx", "txt", "md", "markdown"].contains(&kind.as_str()) {
        return Err("PDF·DOCX·TXT·Markdown 파일을 선택해 주세요.".into());
    }
    let meta = std::fs::metadata(path).map_err(|_| "선택한 파일을 읽지 못했습니다.")?;
    if !meta.is_file() || meta.len() == 0 || meta.len() > MAX_FILE {
        return Err("비어 있지 않은 50MiB 이하의 일반 파일을 선택해 주세요.".into());
    }
    Ok(kind)
}
fn plain_text(bytes: Vec<u8>) -> Result<String, String> {
    let text = if bytes.starts_with(&[0xff, 0xfe]) || bytes.starts_with(&[0xfe, 0xff]) {
        if !bytes.len().is_multiple_of(2) {
            return Err("UTF-16 문서의 인코딩을 확인해 주세요.".into());
        }
        let little = bytes[0] == 0xff;
        let values: Vec<u16> = bytes[2..]
            .as_chunks::<2>()
            .0
            .iter()
            .map(|&p| {
                if little {
                    u16::from_le_bytes(p)
                } else {
                    u16::from_be_bytes(p)
                }
            })
            .collect();
        String::from_utf16(&values).map_err(|_| "문서를 UTF-8 또는 UTF-16으로 저장해 주세요.")?
    } else {
        String::from_utf8(bytes)
            .map_err(|_| "문서를 UTF-8 또는 UTF-16으로 저장해 주세요.")?
            .trim_start_matches('\u{feff}')
            .to_string()
    };
    if text
        .chars()
        .any(|c| c.is_control() && !matches!(c, '\n' | '\r' | '\t'))
    {
        return Err(
            "문서에 읽을 수 없는 제어 문자가 있습니다. 텍스트 파일을 확인해 주세요.".into(),
        );
    }
    Ok(text.replace("\r\n", "\n").replace('\r', "\n"))
}
fn word_xml(xml: &str) -> Result<String, String> {
    let doc = roxmltree::Document::parse_with_options(
        xml,
        roxmltree::ParsingOptions {
            allow_dtd: false,
            nodes_limit: 500_000,
            ..Default::default()
        },
    )
    .map_err(|_| "DOCX 본문을 읽지 못했습니다. 손상되거나 지원하지 않는 XML입니다.")?;
    let word = |n: roxmltree::Node| {
        n.tag_name().namespace().is_some_and(|v| {
            v == "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
                || v == "http://purl.oclc.org/ooxml/wordprocessingml/main"
        })
    };
    let body = doc
        .descendants()
        .find(|n| n.is_element() && word(*n) && n.tag_name().name() == "body")
        .ok_or("DOCX 본문이 없습니다.")?;
    let mut out = String::new();
    for n in body.descendants().filter(|n| n.is_element() && word(*n)) {
        if n.ancestors()
            .any(|a| word(a) && a.tag_name().name() == "del")
        {
            continue;
        }
        match n.tag_name().name() {
            "p" => {
                if !out.is_empty() {
                    out.push_str("\n\n");
                }
            }
            "t" => out.push_str(n.text().unwrap_or("")),
            "tab" => out.push('\t'),
            "br" | "cr" => out.push('\n'),
            _ => {}
        }
    }
    Ok(out)
}
fn docx(path: &Path) -> Result<String, String> {
    let file = std::fs::File::open(path).map_err(|_| "DOCX를 열지 못했습니다.")?;
    let mut archive =
        zip::ZipArchive::new(file).map_err(|_| "DOCX 압축 구조를 읽지 못했습니다.")?;
    if archive.len() > 4096 {
        return Err("DOCX 내부 항목이 너무 많습니다. 필요한 내용을 텍스트로 저장해 주세요.".into());
    }
    let entry = archive
        .by_name("word/document.xml")
        .map_err(|_| "DOCX 본문이 없거나 암호화되어 있습니다.")?;
    if entry.size() > MAX_XML {
        return Err("DOCX 본문은 압축 해제 후 4MiB 이내여야 합니다.".into());
    }
    let mut bytes = Vec::new();
    entry
        .take(MAX_XML + 1)
        .read_to_end(&mut bytes)
        .map_err(|_| "DOCX 본문 압축을 읽지 못했습니다.")?;
    if bytes.len() as u64 > MAX_XML {
        return Err("DOCX 본문이 너무 큽니다.".into());
    }
    word_xml(&plain_text(bytes)?)
}
fn read_text_document(path: &Path, kind: &str) -> Result<Content, String> {
    let text = if kind == "docx" {
        docx(path)?
    } else {
        let file = std::fs::File::open(path).map_err(|_| "문서를 열지 못했습니다.")?;
        let mut bytes = Vec::new();
        file.take(MAX_XML + 1)
            .read_to_end(&mut bytes)
            .map_err(|_| "문서를 읽지 못했습니다.")?;
        if bytes.len() as u64 > MAX_XML {
            return Err("텍스트 문서는 4MiB 이내여야 합니다.".into());
        }
        plain_text(bytes)?
    };
    let truncated = text.chars().count() > MAX_TEXT;
    let text = text.chars().take(MAX_TEXT).collect::<String>();
    let characters = text.chars().count();
    let mut warnings = vec![if kind == "docx" {
        "DOCX 본문만 읽습니다. 그림·머리글·각주·메모와 수정 이력은 빠질 수 있습니다.".into()
    } else {
        "문서의 글자를 그대로 읽었습니다. Markdown의 이미지나 연결된 외부 파일은 읽지 않습니다."
            .into()
    }];
    if truncated {
        warnings.push(
            "추출 한도 20만 자에 도달했습니다. 표시된 범위만 검색·선택할 수 있습니다.".into(),
        );
    }
    Ok(Content {
        pages: vec![Page {
            index: 1,
            label: "본문".into(),
            text,
            method: "text".into(),
        }],
        page_count: 1,
        warnings,
        characters,
        truncated,
        ocr_languages: vec![],
    })
}
fn pdf_reader() -> Result<PathBuf, String> {
    let bundled = std::env::current_exe()
        .map_err(|_| "앱 위치를 확인하지 못했습니다.")?
        .parent()
        .ok_or("앱 위치를 확인하지 못했습니다.")?
        .join("document-reader");
    if bundled.is_file() {
        return Ok(bundled);
    }
    #[cfg(debug_assertions)]
    {
        let arch = if cfg!(target_arch = "aarch64") {
            "aarch64"
        } else {
            "x86_64"
        };
        let dev = Path::new(env!("CARGO_MANIFEST_DIR"))
            .join(format!("binaries/document-reader-{arch}-apple-darwin"));
        if dev.is_file() {
            return Ok(dev);
        }
    }
    Err("PDF 읽기 도구가 없습니다. 앱을 다시 설치해 주세요.".into())
}
async fn bounded_output(
    mut child: tokio::process::Child,
    deadline: Duration,
) -> Result<Vec<u8>, String> {
    let result = tokio::time::timeout(deadline, async {
        let stdout = child
            .stdout
            .take()
            .ok_or("문서 읽기 응답을 받지 못했습니다.")?;
        let mut bytes = Vec::new();
        stdout
            .take(MAX_RESPONSE + 1)
            .read_to_end(&mut bytes)
            .await
            .map_err(|_| "문서 읽기 응답을 받지 못했습니다.")?;
        if bytes.len() as u64 > MAX_RESPONSE {
            return Err("추출 결과가 너무 큽니다. 필요한 부분을 나눈 파일로 가져와 주세요.".into());
        }
        let status = child
            .wait()
            .await
            .map_err(|_| "문서 읽기를 완료하지 못했습니다.")?;
        if !status.success() {
            let error = serde_json::from_slice::<serde_json::Value>(&bytes)
                .ok()
                .and_then(|v| v["error"].as_str().map(str::to_owned));
            return Err(
                error.unwrap_or("PDF 읽기 도구가 종료되었습니다. 파일을 확인해 주세요.".into())
            );
        }
        Ok(bytes)
    })
    .await
    .map_err(|_| {
        "문서 읽기가 45초를 넘었습니다. 필요한 쪽을 나누어 다시 가져와 주세요.".to_owned()
    })?;
    result
}
async fn read_pdf(path: &Path, ocr: bool) -> Result<Content, String> {
    let child = tokio::process::Command::new(pdf_reader()?)
        .arg(if ocr { "ocr" } else { "text" })
        .arg(path)
        .stdout(Stdio::piped())
        .stderr(Stdio::null())
        .kill_on_drop(true)
        .spawn()
        .map_err(|_| "PDF 읽기 도구를 시작하지 못했습니다.")?;
    let bytes = bounded_output(child, Duration::from_secs(45)).await?;
    let result: Content =
        serde_json::from_slice(&bytes).map_err(|_| "PDF 읽기 결과를 확인하지 못했습니다.")?;
    if result.pages.len() > 300
        || result.characters > MAX_TEXT
        || result.page_count < result.pages.len()
        || result.pages.iter().any(|p| p.text.chars().count() > 50_000)
    {
        return Err("PDF 읽기 결과의 크기를 확인해 주세요.".into());
    }
    Ok(result)
}
#[tauri::command]
pub(super) fn cancel_document_import(request_id: String) {
    let mut c = CANCEL.lock().unwrap();
    if c.as_ref().is_some_and(|(id, _)| id == &request_id) {
        if let Some((_, tx)) = c.take() {
            let _ = tx.send(());
        }
    }
}
#[tauri::command]
pub(super) async fn import_reference_document(
    app: tauri::AppHandle,
    state: tauri::State<'_, super::AppState>,
    request_id: String,
    ocr: bool,
) -> Result<Option<ImportedDocument>, String> {
    if request_id.is_empty()
        || request_id.len() > 128
        || !request_id
            .bytes()
            .all(|c| c.is_ascii_alphanumeric() || c == b'-')
    {
        return Err("가져오기 요청 번호를 확인해 주세요.".into());
    }
    if state.0.busy.load(Ordering::Acquire) {
        return Err("회의를 종료한 뒤 자료를 가져와 주세요.".into());
    }
    if BUSY.swap(true, Ordering::AcqRel) {
        return Err("자료 가져오기가 진행 중입니다.".into());
    }
    let _guard = Guard(request_id.clone());
    let (tx, mut cancelled) = oneshot::channel();
    *CANCEL.lock().unwrap() = Some((request_id, tx));
    let (tx, path) = oneshot::channel();
    app.dialog()
        .file()
        .set_title("회의 참고 자료 가져오기")
        .add_filter("PDF·문서", &["pdf", "docx", "txt", "md", "markdown"])
        .pick_file(move |file| {
            let _ = tx.send(file);
        });
    let selected = tokio::select! {_=&mut cancelled=>return Err("가져오기를 취소했습니다.".into()),value=path=>value.map_err(|_|"파일 선택 창이 닫혔습니다.")?};
    let Some(file) = selected else {
        return Ok(None);
    };
    if state.0.busy.load(Ordering::Acquire) {
        return Err("회의를 종료한 뒤 자료를 가져와 주세요.".into());
    }
    let path = file
        .into_path()
        .map_err(|_| "이 Mac의 파일을 선택해 주세요.")?;
    let kind = file_kind(&path)?;
    let filename = path
        .file_name()
        .and_then(|s| s.to_str())
        .unwrap_or("참고 자료")
        .to_owned();
    let content = tokio::select! {_=&mut cancelled=>return Err("가져오기를 취소했습니다.".into()),value=async{
     if kind=="pdf"{read_pdf(&path,ocr).await}else{let path=path.clone();let kind=kind.clone();tokio::task::spawn_blocking(move||read_text_document(&path,&kind)).await.map_err(|_|"문서 읽기를 완료하지 못했습니다.".to_owned())?}
    }=>value?};
    Ok(Some(ImportedDocument {
        filename,
        format: kind,
        content,
    }))
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::io::{Cursor, Write};
    fn temp() -> PathBuf {
        let d = std::env::temp_dir().join(format!(
            "yeoul-document-{}-{}",
            std::process::id(),
            std::time::SystemTime::now()
                .duration_since(std::time::UNIX_EPOCH)
                .unwrap()
                .as_nanos()
        ));
        std::fs::create_dir(&d).unwrap();
        d
    }
    fn word(text: &str) -> String {
        format!(
            r#"<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body>{text}</w:body></w:document>"#
        )
    }
    #[test]
    fn reads_utf8_utf16_and_refuses_binary_or_invalid_encoding() {
        assert_eq!(plain_text(b"\xef\xbb\xbfA\r\nB".to_vec()).unwrap(), "A\nB");
        for little in [true, false] {
            let mut b = if little {
                vec![255, 254]
            } else {
                vec![254, 255]
            };
            for c in "한국어 বাংলা ខ្មែរ".encode_utf16() {
                b.extend(if little {
                    c.to_le_bytes()
                } else {
                    c.to_be_bytes()
                });
            }
            assert_eq!(plain_text(b).unwrap(), "한국어 বাংলা ខ្មែរ");
        }
        for b in [vec![0xff], b"a\0b".to_vec(), vec![255, 254, 0]] {
            assert!(plain_text(b).is_err());
        }
    }
    #[test]
    fn parses_docx_body_unicode_entities_tables_and_excludes_tracked_deletions() {
        let xml=word("<w:p><w:r><w:t>A &amp; B</w:t><w:tab/><w:t>বাংলা ខ្មែរ</w:t></w:r><w:del><w:r><w:t>DELETED</w:t></w:r></w:del></w:p><w:tbl><w:tr><w:tc><w:p><w:r><w:t>Cell</w:t><w:br/><w:t>2</w:t></w:r></w:p></w:tc></w:tr></w:tbl>");
        let s = word_xml(&xml).unwrap();
        assert_eq!(s, "A & B\tবাংলা ខ្មែរ\n\nCell\n2");
        assert!(!s.contains("DELETED"));
        assert!(
            word_xml("<!DOCTYPE doc [<!ENTITY x SYSTEM 'file:///etc/passwd'>]><doc>&x;</doc>")
                .is_err()
        );
    }
    #[test]
    fn reads_actual_docx_archive_and_reports_plain_text_limits() {
        let d = temp();
        let path = d.join("source.DOCX");
        let mut z = zip::ZipWriter::new(Cursor::new(Vec::new()));
        z.start_file(
            "word/document.xml",
            zip::write::SimpleFileOptions::default(),
        )
        .unwrap();
        z.write_all(word("<w:p><w:r><w:t>자료 확인</w:t></w:r></w:p>").as_bytes())
            .unwrap();
        std::fs::write(&path, z.finish().unwrap().into_inner()).unwrap();
        assert_eq!(file_kind(&path).unwrap(), "docx");
        assert_eq!(
            read_text_document(&path, "docx").unwrap().pages[0].text,
            "자료 확인"
        );
        let t = d.join("long.txt");
        std::fs::write(&t, "가".repeat(MAX_TEXT + 1)).unwrap();
        let result = read_text_document(&t, "txt").unwrap();
        assert!(result.truncated);
        assert_eq!(result.characters, MAX_TEXT);
        assert!(file_kind(&d).is_err());
        std::fs::remove_dir_all(d).unwrap();
    }
    #[test]
    fn rejects_zip_expansion_over_limit_and_non_documents() {
        let d = temp();
        let path = d.join("bomb.docx");
        let mut z = zip::ZipWriter::new(Cursor::new(Vec::new()));
        z.start_file(
            "word/document.xml",
            zip::write::SimpleFileOptions::default(),
        )
        .unwrap();
        z.write_all(&vec![b'x'; MAX_XML as usize + 1]).unwrap();
        std::fs::write(&path, z.finish().unwrap().into_inner()).unwrap();
        assert!(read_text_document(&path, "docx")
            .unwrap_err()
            .contains("4MiB"));
        let path = d.join("file.html");
        std::fs::write(&path, "<script>x</script>").unwrap();
        assert!(file_kind(&path).is_err());
        std::fs::remove_dir_all(d).unwrap();
    }
    #[test]
    fn reads_office_generated_fixture_with_six_languages_and_table_values() {
        let d = temp();
        let path = d.join("six-languages.docx");
        std::fs::write(
            &path,
            include_bytes!("../native/tests/fixtures/six-languages.docx"),
        )
        .unwrap();
        let result = read_text_document(&path, "docx").unwrap();
        let text = &result.pages[0].text;
        for value in [
            "한국어",
            "English",
            "Русский",
            "Tiếng Việt",
            "ខ្មែរ",
            "বাংলা",
            "Benchmark",
            "27",
            "INJECTED_9999",
        ] {
            assert!(text.contains(value), "{value}");
        }
        assert!(!result.truncated);
        std::fs::remove_dir_all(d).unwrap();
    }
    #[tokio::test]
    async fn bounds_runaway_reader_output_and_time() {
        let yes = tokio::process::Command::new("/usr/bin/yes")
            .stdout(Stdio::piped())
            .stderr(Stdio::null())
            .kill_on_drop(true)
            .spawn()
            .unwrap();
        assert!(bounded_output(yes, Duration::from_secs(3))
            .await
            .unwrap_err()
            .contains("추출 결과가 너무 큽니다"));
        let sleeping = tokio::process::Command::new("/bin/sleep")
            .arg("30")
            .stdout(Stdio::piped())
            .kill_on_drop(true)
            .spawn()
            .unwrap();
        assert!(bounded_output(sleeping, Duration::from_millis(30))
            .await
            .unwrap_err()
            .contains("45초"));
    }
    #[tokio::test]
    async fn bridges_real_pdf_reader_and_validates_its_json_response() {
        let fixtures = Path::new(env!("CARGO_MANIFEST_DIR")).join("native/tests/fixtures");
        let text = read_pdf(&fixtures.join("release-reference.pdf"), true)
            .await
            .unwrap();
        assert_eq!(text.pages.len(), 2);
        assert!(text.pages[0].text.contains("Asker benchmark: 27"));
        assert!(text.ocr_languages.is_empty());
        let imported = ImportedDocument {
            filename: "reference.pdf".into(),
            format: "pdf".into(),
            content: text,
        };
        let json = serde_json::to_value(imported).unwrap();
        assert_eq!(json["pageCount"], 2);
        assert_eq!(json["pages"][1]["index"], 2);
        let scan = read_pdf(&fixtures.join("scanned-reference.pdf"), true)
            .await
            .unwrap();
        assert_eq!(scan.pages[0].method, "ocr");
        assert!(scan.pages[0].text.contains("Asker"));
        assert!(read_pdf(&fixtures.join("locked-reference.pdf"), false)
            .await
            .unwrap_err()
            .contains("암호"));
    }
    #[test]
    fn stale_cancel_does_not_interrupt_new_import() {
        let (tx, mut rx) = oneshot::channel();
        *CANCEL.lock().unwrap() = Some(("new".into(), tx));
        cancel_document_import("old".into());
        assert!(matches!(
            rx.try_recv(),
            Err(oneshot::error::TryRecvError::Empty)
        ));
        cancel_document_import("new".into());
        assert!(rx.try_recv().is_ok());
    }
}
