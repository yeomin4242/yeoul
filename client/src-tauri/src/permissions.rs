//! Permission metadata only. Never starts capture, opens the keychain, or sends network traffic.
use serde::Serialize;

#[derive(Debug, Serialize, PartialEq)]
#[serde(rename_all = "camelCase")]
enum MicrophonePermission { NotDetermined, Restricted, Denied, Granted, Unknown }

impl From<i32> for MicrophonePermission {
    fn from(value: i32) -> Self {
        match value {
            0 => Self::NotDetermined,
            1 => Self::Restricted,
            2 => Self::Denied,
            3 => Self::Granted,
            _ => Self::Unknown,
        }
    }
}

#[derive(Debug, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct CapturePermissions {
    microphone: MicrophonePermission,
    screen_recording: Option<bool>,
    accessibility: Option<bool>,
}

#[cfg(target_os = "macos")]
extern "C" {
    fn caption_microphone_permission() -> i32;
    fn caption_screen_permission() -> i32;
    fn caption_accessibility_permission() -> i32;
}

#[tauri::command]
pub async fn capture_permissions() -> Result<CapturePermissions, String> {
    tokio::task::spawn_blocking(|| {
        #[cfg(target_os = "macos")]
        unsafe {
            CapturePermissions {
                microphone: caption_microphone_permission().into(),
                screen_recording: Some(caption_screen_permission() == 1),
                accessibility: Some(caption_accessibility_permission() == 1),
            }
        }
        #[cfg(not(target_os = "macos"))]
        CapturePermissions { microphone: MicrophonePermission::Unknown, screen_recording: None, accessibility: None }
    }).await.map_err(|_| "권한 상태를 확인하지 못했습니다.".into())
}

// Opens the app only after the user presses its button; never changes a grant.
#[tauri::command]
pub fn open_privacy_settings() -> Result<(), String> {
    #[cfg(target_os = "macos")]
    {
        let status = std::process::Command::new("/usr/bin/open")
            .args(["-b", "com.apple.systempreferences"]).status()
            .map_err(|_| "시스템 설정을 열지 못했습니다.".to_string())?;
        if !status.success() { return Err("시스템 설정을 열지 못했습니다.".into()); }
        Ok(())
    }
    #[cfg(not(target_os = "macos"))]
    Err("macOS 시스템 설정에서 권한을 확인해 주세요.".into())
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn microphone_states_preserve_denied_restricted_and_unknown() {
        assert_eq!((0..=3).map(MicrophonePermission::from).collect::<Vec<_>>(),
            vec![MicrophonePermission::NotDetermined, MicrophonePermission::Restricted, MicrophonePermission::Denied, MicrophonePermission::Granted]);
        assert_eq!(MicrophonePermission::from(99), MicrophonePermission::Unknown);
        let value = serde_json::to_value(CapturePermissions {
            microphone: 0.into(), screen_recording: Some(false), accessibility: None,
        }).unwrap();
        assert_eq!(value, serde_json::json!({"microphone":"notDetermined","screenRecording":false,"accessibility":null}));
    }
    #[tokio::test]
    async fn native_preflight_bridge_returns_metadata_without_starting_a_session() {
        let value = serde_json::to_value(capture_permissions().await.unwrap()).unwrap();
        assert_eq!(value.as_object().unwrap().len(), 3);
        assert!(value["microphone"].is_string());
        #[cfg(target_os = "macos")]
        assert!(value["screenRecording"].is_boolean() && value["accessibility"].is_boolean());
        println!("Read-only permission metadata in test-runner context: {value}");
    }
}
