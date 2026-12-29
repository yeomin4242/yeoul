//! Client settings, Tailscale/TLS endpoint validation, and macOS Keychain credentials.
use super::*;

pub(super) const LANGUAGES: [&str; 6] = ["ko", "en", "ru", "vi", "km", "bn"];

#[derive(Clone, Debug, Serialize, Deserialize)]
pub(super) struct ReferenceDocument {
    pub(super) title: String,
    pub(super) text: String,
}

#[derive(Clone, Debug, Default, Serialize, Deserialize)]
#[serde(default, deny_unknown_fields)]
pub(super) struct PersonalContext {
    pub(super) enabled: bool,
    pub(super) name: String,
    pub(super) role: String,
    pub(super) company: String,
    pub(super) focus: String,
}

#[derive(Clone, Debug, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub(super) struct Settings {
    #[serde(default)]
    pub(super) personal_context: PersonalContext,
    #[serde(skip)]
    pub(super) meeting_title: String,
    pub(super) endpoint: String,
    pub(super) languages: Vec<String>,
    #[serde(default)]
    pub(super) translation_language: Option<String>,
    #[serde(default)]
    pub(super) fallback_language: Option<String>,
    #[serde(default, skip_serializing_if = "std::ops::Not::not")]
    pub(super) transcription_only: bool,
    pub(super) mic_language: String,
    pub(super) system_language: String,
    pub(super) mic_enabled: bool,
    pub(super) system_enabled: bool,
    #[serde(default = "default_save_transcript")]
    pub(super) save_transcript: bool,
    #[serde(default)]
    pub(super) save_audio: bool,
    #[serde(default)]
    pub(super) offline_recovery: bool,
    #[serde(default)]
    pub(super) auto_notes: bool,
    #[serde(default = "default_auto_notes_language")]
    pub(super) auto_notes_language: String,
    #[serde(default)]
    pub(super) context_enabled: bool,
    #[serde(default)]
    pub(super) meeting_topic: String,
    #[serde(default)]
    pub(super) reference_documents: Vec<ReferenceDocument>,
}

pub(super) fn summary_profile(settings: &Settings) -> Value {
    if settings.save_transcript && settings.personal_context.enabled {
        serde_json::to_value(&settings.personal_context).unwrap()
    } else {
        Value::Null
    }
}

pub(super) fn profile_acknowledged(settings: &Settings, event: &Value) -> bool {
    summary_profile(settings).is_null()
        || event["personal_context"]["version"].as_u64() == Some(1)
            && event["personal_context"]["enabled"].is_boolean()
}

pub(super) fn automatic_language_acknowledged(event: &Value) -> bool {
    event["language_detection"].as_str() == Some("selected_languages")
}

fn default_auto_notes_language() -> String {
    "ko".into()
}

fn default_save_transcript() -> bool {
    true
}

impl Default for Settings {
    fn default() -> Self {
        Self {
            meeting_title: String::new(),
            endpoint: "ws://127.0.0.1:8765/ws".into(),
            languages: vec!["ko".into(), "en".into()],
            translation_language: None,
            fallback_language: None,
            transcription_only: false,
            mic_language: "ko".into(),
            system_language: "en".into(),
            mic_enabled: true,
            system_enabled: true,
            save_transcript: true,
            save_audio: false,
            offline_recovery: false,
            auto_notes: false,
            auto_notes_language: "ko".into(),
            personal_context: PersonalContext::default(),
            context_enabled: false,
            meeting_topic: String::new(),
            reference_documents: Vec::new(),
        }
    }
}

pub(super) fn is_tailscale_address(host: &str) -> bool {
    if let Ok(ipv4) = host.parse::<std::net::Ipv4Addr>() {
        let [a, b, _, _] = ipv4.octets();
        return a == 100 && (b & 0b1100_0000) == 64;
    }
    let trimmed = host.trim_start_matches('[').trim_end_matches(']');
    if let Ok(ipv6) = trimmed.parse::<std::net::Ipv6Addr>() {
        let [s0, s1, s2, ..] = ipv6.segments();
        return s0 == 0xfd7a && s1 == 0x115c && s2 == 0xa1e0;
    }
    false
}

pub(super) fn validate(s: &Settings) -> Result<(), String> {
    if s.meeting_title.chars().count() > 200 || s.meeting_title.chars().any(char::is_control) {
        return Err("회의 제목은 줄바꿈 없이 200자 이내로 입력해 주세요.".into());
    }
    let body_ok = |value: &str, limit: usize| {
        value.chars().count() <= limit
            && !value
                .chars()
                .any(|c| c.is_control() && !matches!(c, '\n' | '\r' | '\t'))
    };
    let profile = &s.personal_context;
    if [
        (&profile.name, 80),
        (&profile.role, 120),
        (&profile.company, 120),
    ]
    .iter()
    .any(|(value, limit)| value.chars().count() > *limit || value.chars().any(char::is_control))
        || !body_ok(&profile.focus, 300)
    {
        return Err("이름 80자, 역할·회사 120자, 관심 주제 300자 이내로 입력해 주세요.".into());
    }
    if !body_ok(&s.meeting_topic, 500)
        || s.reference_documents.len() > 3
        || s.reference_documents
            .iter()
            .map(|d| d.text.chars().count())
            .sum::<usize>()
            > 2000
        || s.reference_documents.iter().any(|d| {
            d.title.trim().is_empty()
                || d.title.chars().count() > 80
                || d.title.chars().any(char::is_control)
                || d.text.trim().is_empty()
                || !body_ok(&d.text, 1200)
        })
    {
        return Err("회의 문맥 500자, 참고 자료 3개/본문 합계 2,000자와 제목·내용을 확인해 주세요.".into());
    }
    if !["ko", "en"].contains(&s.auto_notes_language.as_str()) {
        return Err("자동 정리 언어는 한국어 또는 영어를 선택해 주세요.".into());
    }
    let u = url::Url::parse(&s.endpoint).map_err(|_| "서버 주소를 확인해 주세요.")?;
    if !["ws", "wss"].contains(&u.scheme())
        || u.host_str().is_none()
        || !u.username().is_empty()
        || u.password().is_some()
        || u.query().is_some()
        || u.fragment().is_some()
    {
        return Err("토큰이나 쿼리가 없는 ws:// 또는 wss:// 주소가 필요합니다.".into());
    }
    if u.scheme() == "ws"
        && !u.host_str().is_some_and(|host| {
            matches!(host, "127.0.0.1" | "localhost" | "[::1]" | "::1")
                || is_tailscale_address(host)
        })
    {
        return Err("원격 서버에는 wss:// 보안 연결(또는 Tailscale IP)을 사용해 주세요.".into());
    }
    if s.languages.is_empty()
        || s.languages.len() > LANGUAGES.len()
        || s.languages
            .iter()
            .collect::<std::collections::HashSet<_>>()
            .len()
            != s.languages.len()
        || s.languages.iter().any(|l| !LANGUAGES.contains(&l.as_str()))
        || !s.languages.contains(&s.mic_language)
        || !s.languages.contains(&s.system_language)
    {
        return Err("인식할 언어를 하나 이상 선택해 주세요.".into());
    }
    if s.translation_language
        .as_ref()
        .is_some_and(|l| !s.languages.contains(l))
        || s.fallback_language
            .as_ref()
            .is_some_and(|l| !s.languages.contains(l) || Some(l) == s.translation_language.as_ref())
    {
        return Err("선택한 언어 안에서 서로 다른 번역 언어를 지정해 주세요.".into());
    }
    if !s.mic_enabled && !s.system_enabled {
        return Err("입력을 하나 이상 켜 주세요.".into());
    }
    Ok(())
}

pub(super) const KEYCHAIN_SERVICE: &str = "yeoul";

pub(super) fn credential() -> Result<keyring::Entry, String> {
    keyring::Entry::new(KEYCHAIN_SERVICE, "server-bearer")
        .map_err(|_| "키체인에 접근할 수 없습니다.".into())
}

#[tauri::command]
pub(super) async fn load_settings(state: tauri::State<'_, AppState>) -> Result<Value, String> {
    let settings = state.0.settings.lock().unwrap().clone();
    let snapshot = state.0.snapshot.lock().unwrap().clone();
    let has_token = tokio::task::spawn_blocking(|| {
        use security_framework::item::{ItemClass, ItemSearchOptions, Limit};
        ItemSearchOptions::new()
            .class(ItemClass::generic_password())
            .service(KEYCHAIN_SERVICE)
            .account("server-bearer")
            .load_attributes(true)
            .load_data(false)
            .limit(Limit::Max(1))
            .search()
            .map(|items| !items.is_empty())
            .unwrap_or(false)
    })
    .await
    .map_err(|_| "키체인 상태를 확인하지 못했습니다.")?;
    Ok(json!({"settings":settings,"hasToken":has_token,"snapshot":snapshot}))
}

#[tauri::command]
pub(super) fn save_settings(
    app: tauri::AppHandle,
    state: tauri::State<AppState>,
    settings: Settings,
    token: Option<String>,
) -> Result<(), String> {
    if state.0.busy.load(Ordering::Acquire) {
        return Err("회의를 종료한 뒤 설정을 변경해 주세요.".into());
    }
    validate(&settings)?;
    if let Some(token) = token {
        if !token.trim().is_empty() {
            credential()?
                .set_password(token.trim())
                .map_err(|_| "키체인 저장을 허용해 주세요.".to_string())?;
        }
    }
    let dir = app
        .path()
        .app_config_dir()
        .map_err(|_| "설정 경로를 열 수 없습니다.")?;
    std::fs::create_dir_all(&dir).map_err(|_| "설정 폴더를 만들 수 없습니다.")?;
    let path = dir.join("settings.json");
    let temp = dir.join("settings.tmp");
    std::fs::write(&temp, serde_json::to_vec_pretty(&settings).unwrap())
        .map_err(|_| "설정을 저장하지 못했습니다.")?;
    std::fs::rename(temp, path).map_err(|_| "설정을 저장하지 못했습니다.")?;
    *state.0.settings.lock().unwrap() = settings;
    Ok(())
}

#[tauri::command]
pub(super) fn import_local_token() -> Result<(), String> {
    // Fixed local development location; file contents never cross IPC or enter logs.
    let path = std::path::Path::new(env!("CARGO_MANIFEST_DIR")).join("../../work/server-token");
    let token = std::fs::read_to_string(path)
        .map_err(|_| "로컬 토큰 파일이 없습니다. 서버를 먼저 시작해 주세요.".to_string())?;
    if token.trim().is_empty() {
        return Err("토큰 파일이 비어 있습니다.".into());
    }
    credential()?
        .set_password(token.trim())
        .map_err(|_| "키체인 저장을 허용해 주세요.".into())
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub(super) struct PreparationStart {
    pub(super) id: String,
    pub(super) revision: u64,
}

pub(super) fn validate_preparation_start(
    preparation: &Option<PreparationStart>,
    settings: &Settings,
) -> Result<(), String> {
    if let Some(value) = preparation {
        if !settings.save_transcript {
            return Err("회의 준비를 기록과 연결하려면 전사 저장을 켜 주세요.".into());
        }
        if value.revision == 0
            || value.id.is_empty()
            || value.id.len() > 128
            || !value
                .id
                .bytes()
                .all(|c| c.is_ascii_alphanumeric() || c == b'_' || c == b'-')
        {
            return Err("선택한 회의 준비를 다시 확인해 주세요.".into());
        }
    }
    Ok(())
}
