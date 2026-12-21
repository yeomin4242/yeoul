import AVFoundation
import CoreGraphics
import ApplicationServices

// Read-only preflight. No requestAccess, capture session, window enumeration,
// permission prompt, or audio/device read is allowed on this path.
@_cdecl("caption_microphone_permission")
func caption_microphone_permission() -> Int32 {
    switch AVCaptureDevice.authorizationStatus(for: .audio) {
    case .notDetermined: return 0
    case .restricted: return 1
    case .denied: return 2
    case .authorized: return 3
    @unknown default: return -1
    }
}

@_cdecl("caption_screen_permission")
func caption_screen_permission() -> Int32 {
    CGPreflightScreenCaptureAccess() ? 1 : 0
}

@_cdecl("caption_accessibility_permission")
func caption_accessibility_permission() -> Int32 {
    AXIsProcessTrusted() ? 1 : 0
}
