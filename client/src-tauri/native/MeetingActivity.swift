import Foundation
import CoreAudio

// Metadata only. This probe never opens an audio device, reads PCM, prompts for
// permissions, reads window/chat text, or returns unrelated process identities.
enum MeetingActivityProbe {
    static let bundles: [(String, String)] = [
        ("us.zoom.xos", "zoom"), ("us.zoom.videomeetings", "zoom"),
        ("us.zoom.caphost", "zoom"), ("us.zoom.airhost", "zoom"),
        ("us.zoom.aomhost", "zoom"), ("us.zoom.transcode", "zoom"),
        ("com.microsoft.teams2", "teams"), ("com.microsoft.teams", "teams"),
        ("com.tinyspeck.slackmacgap", "slack"),
        ("com.cisco.webexmeetings", "webex"), ("com.cisco.webex", "webex"),
        ("com.cisco.webex.meetings", "webex"), ("com.webex.meetingmanager", "webex"),
        ("com.webex.meeting", "webex"), ("com.cisco.webexmeetingsapp", "webex"),
        ("cisco-systems.spark", "webex")
    ]
    static func appID(_ bundle: String) -> String? {
        let normalized = bundle.lowercased()
        return bundles.first { normalized == $0.0 || normalized.hasPrefix($0.0 + ".") }?.1
    }
    static func address(_ selector: AudioObjectPropertySelector) -> AudioObjectPropertyAddress {
        AudioObjectPropertyAddress(mSelector: selector, mScope: kAudioObjectPropertyScopeGlobal, mElement: kAudioObjectPropertyElementMain)
    }
    static func observation() -> [String: Any] {
        guard #available(macOS 14.2, *) else { return ["supported": false, "complete": false, "active_apps": []] }
        var listAddress = address(kAudioHardwarePropertyProcessObjectList), size: UInt32 = 0
        let system = AudioObjectID(kAudioObjectSystemObject)
        guard AudioObjectHasProperty(system, &listAddress),
              AudioObjectGetPropertyDataSize(system, &listAddress, 0, nil, &size) == noErr,
              size <= 65_536, size % UInt32(MemoryLayout<AudioObjectID>.size) == 0 else {
            return ["supported": true, "complete": false, "active_apps": []]
        }
        if size == 0 { return ["supported": true, "complete": true, "active_apps": []] }
        var objects = [AudioObjectID](repeating: 0, count: Int(size) / MemoryLayout<AudioObjectID>.size)
        let read = objects.withUnsafeMutableBytes { bytes in
            AudioObjectGetPropertyData(system, &listAddress, 0, nil, &size, bytes.baseAddress!)
        }
        guard read == noErr else { return ["supported": true, "complete": false, "active_apps": []] }
        var active = Set<String>(), complete = true
        for object in objects.prefix(Int(size) / MemoryLayout<AudioObjectID>.size) {
            var bundleAddress = address(kAudioProcessPropertyBundleID)
            var bundle: Unmanaged<CFString>?, bundleSize = UInt32(MemoryLayout<Unmanaged<CFString>?>.size)
            guard AudioObjectGetPropertyData(object, &bundleAddress, 0, nil, &bundleSize, &bundle) == noErr, let retained = bundle else {
                // A process disappearing during enumeration is unknown, not proof
                // that a previously observed call ended.
                complete = false; continue
            }
            let bundleID = retained.takeRetainedValue() as String
            guard let app = appID(bundleID) else { continue }
            var inputAddress = address(kAudioProcessPropertyIsRunningInput), input: UInt32 = 0, inputSize = UInt32(MemoryLayout<UInt32>.size)
            guard AudioObjectGetPropertyData(object, &inputAddress, 0, nil, &inputSize, &input) == noErr else { complete = false; continue }
            if input != 0 { active.insert(app) }
        }
        return ["supported": true, "complete": complete, "active_apps": active.sorted()]
    }
}

typealias MeetingActivityCallback = @convention(c) (UnsafeMutableRawPointer?, UnsafePointer<CChar>?) -> Void
@_cdecl("meeting_observe_activity")
func meeting_observe_activity(_ context: UnsafeMutableRawPointer?, _ callback: MeetingActivityCallback) {
    let data = (try? JSONSerialization.data(withJSONObject: MeetingActivityProbe.observation(), options: [.sortedKeys])) ?? Data("{\"supported\":true,\"complete\":false,\"active_apps\":[]}".utf8)
    String(decoding: data, as: UTF8.self).withCString { callback(context, $0) }
}
