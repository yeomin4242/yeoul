import AppKit

// Unlike makeKeyAndOrderFront / Tauri show(), ordering a passive toast must not
// change the key window or activate the application while someone is typing.
@_cdecl("meeting_window_show_passive")
func meeting_window_show_passive(_ raw: UnsafeMutableRawPointer?) -> Int32 {
    guard Thread.isMainThread, let raw else { return 0 }
    let window = Unmanaged<NSWindow>.fromOpaque(raw).takeUnretainedValue()
    window.orderFrontRegardless()
    return window.isVisible ? 1 : 0
}
