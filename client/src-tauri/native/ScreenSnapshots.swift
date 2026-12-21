import AppKit
import ApplicationServices
import CoreGraphics
import Foundation
import ImageIO
import ScreenCaptureKit
import UniformTypeIdentifiers
import Vision

public typealias ScreenSnapshotCallback = @convention(c) (UnsafePointer<CChar>?) -> Void

// Pure adapters are deliberately conservative: a meeting application's window, a
// sharing toolbar, and a participant gallery are not evidence of shared content.
struct SnapshotAXCandidate {
    let role: String
    let label: String
    let frame: CGRect
}

enum SnapshotLifecycle { case disabled, waiting, running }

enum SnapshotRules {
    static func lifecycle(enabled: Bool, active: Bool) -> SnapshotLifecycle {
        !enabled ? .disabled : (active ? .running : .waiting)
    }
    static let meetingBundles: Set<String> = [
        "com.microsoft.teams2", "com.microsoft.teams", "com.cisco.webexmeetings",
        "com.cisco.webex", "com.cisco.webex.Meetings", "com.webex.meetingmanager",
        "com.webex.meeting", "com.cisco.webexmeetingsapp", "Cisco-Systems.Spark", "com.tinyspeck.slackmacgap"
    ]
    static func bounded(_ value: String, limit: Int) -> String {
        // The server counts Unicode code points, not extended grapheme clusters.
        String(value.unicodeScalars.prefix(limit))
    }
    static func targetIdentity(windowID: UInt32, bundle: String, pid: pid_t) -> String {
        "\(bundle):\(pid):\(windowID)"
    }
    static func windowTitle(_ title: String, mode: Int, lane: SnapshotCaptureLane) -> String {
        let prefix = mode == 2 ? (lane == .selected ? "내 공유 창 · " : "상대 공유 · ") : ""
        return bounded(prefix + title, limit: 512)
    }
    static func acceptsCapture(enabled: Bool, active: Bool, expected: UInt64, current: UInt64) -> Bool {
        enabled && active && expected == current
    }
    static func slackVideoRegion(_ nodes: [SnapshotAXCandidate]) -> CGRect? {
        func key(_ text: String) -> String { text.lowercased().filter { !$0.isWhitespace } }
        // Slack's shared-video button is a sibling of the Huddle header, not
        // its descendant. Require both viewer controls in this same window.
        guard nodes.contains(where: { $0.role == "AXGroup" && key($0.label).contains("허들기본작업") }),
              nodes.contains(where: { $0.role == "AXToolbar" && key($0.label).contains("화면공유zoom제어") }) else { return nil }
        let videos = nodes.filter { $0.role == "AXButton" && key($0.label).contains("크게보기") && $0.frame.width >= 320 && $0.frame.height >= 180 }
        guard videos.count == 1 else { return nil }
        return videos[0].frame
    }
    static func sharedRegion(bundle: String, window: CGRect, nodes: [SnapshotAXCandidate]) -> CGRect? {
        guard meetingBundles.contains(bundle), window.width.isFinite, window.height.isFinite, window.width > 0, window.height > 0 else { return nil }
        let contentRoles: Set<String> = ["AXGroup", "AXImage", "AXScrollArea", "AXWebArea", "AXLayoutArea"]
        let positive = ["shared content", "shared screen", "shared presentation", "presentation content", "presented content", "screen share view", "screen sharing content", "sharing viewer", "content shared by", "공유된 화면", "공유 콘텐츠", "공유한 콘텐츠", "공유된 콘텐츠", "공유된 컨텐츠", "공유 컨텐츠", "발표 화면", "프레젠테이션 콘텐츠"]
        let negative = ["button", "toolbar", "start sharing", "stop sharing", "share your screen", "share screen button", "gallery", "participants", "participant gallery", "camera", "공유 시작", "공유 중지", "화면 공유 버튼", "참가자", "갤러리", "카메라"]
        var resolved = nodes
        if bundle == "com.tinyspeck.slackmacgap", let video = slackVideoRegion(nodes) {
            resolved.append(SnapshotAXCandidate(role: "AXImage", label: "Slack shared content", frame: video))
        }
        return resolved.compactMap { node -> CGRect? in
            let label = node.label.lowercased()
            // Teams exposes the received video as an AXMenuItem at depth 25.
            // Its surrounding viewer includes the participant gallery.
            let teams = bundle == "com.microsoft.teams2" || bundle == "com.microsoft.teams"
            let sharedVideo = teams && node.role == "AXMenuItem" && ["공유한 콘텐츠", "content shared by"].contains(where: label.contains)
            if teams && ["공유 콘텐츠 보기", "shared content view"].contains(where: label.contains) { return nil }
            guard [node.frame.minX, node.frame.minY, node.frame.width, node.frame.height].allSatisfy({ $0.isFinite }), (contentRoles.contains(node.role) || sharedVideo), positive.contains(where: label.contains), !negative.contains(where: label.contains) else { return nil }
            let clipped = node.frame.intersection(window)
            guard !clipped.isNull, clipped.width >= 320, clipped.height >= 180,
                  clipped.width * clipped.height >= 80_000,
                  clipped.width * clipped.height <= window.width * window.height * 0.94,
                  clipped.width * clipped.height >= node.frame.width * node.frame.height * 0.96 else { return nil }
            return clipped
        }.min { $0.width * $0.height < $1.width * $1.height }
    }
    // AX and SCWindow coordinates both use the global top-left display space.
    // Crop only the positively identified region, before OCR, comparison, or JPEG.
    static func pixelCrop(region: CGRect, window: CGRect, width: Int, height: Int) -> CGRect? {
        guard window.width > 0, window.height > 0, width > 0, height > 0,
              [region.minX, region.minY, region.width, region.height, window.minX, window.minY, window.width, window.height].allSatisfy({ $0.isFinite }) else { return nil }
        let clipped = region.intersection(window)
        guard !clipped.isNull, !clipped.isEmpty else { return nil }
        let sx = CGFloat(width) / window.width, sy = CGFloat(height) / window.height
        // Round inward: never include pixels outside the identified region.
        let x = ceil((clipped.minX - window.minX) * sx), y = ceil((clipped.minY - window.minY) * sy)
        let maxX = floor((clipped.maxX - window.minX) * sx), maxY = floor((clipped.maxY - window.minY) * sy)
        guard maxX > x, maxY > y else { return nil }
        return CGRect(x: x, y: y, width: maxX - x, height: maxY - y)
    }
    static func difference(_ left: [UInt8], _ right: [UInt8]) -> Double {
        guard !left.isEmpty, left.count == right.count else { return 1 }
        return zip(left, right).reduce(0.0) { $0 + Double(abs(Int($1.0) - Int($1.1))) } / Double(left.count * 255)
    }
    static func normalizedText(_ value: String) -> String {
        String(value.lowercased().filter { !$0.isWhitespace }.prefix(20_000))
    }
    static func shouldSave(previous: [UInt8]?, previousText: String, next: [UInt8], text: String, stableDifference: Double, elapsed: Double, textVisualChanged: Bool = true) -> Bool {
        guard stableDifference <= 0.025, elapsed >= 5 else { return false }
        guard let previous else { return true }
        let visual = difference(previous, next)
        // OCR runs for every stable scan: sparse text/number changes can disappear
        // in the coarse visual signature. Identical text still ignores cursors.
        return (textVisualChanged && normalizedText(previousText) != normalizedText(text)) || visual >= 0.18
    }
}

// One in-flight identity, not an unbounded image queue. Deduplication advances
// only after the uploader confirms persistence for the same live generation.
struct SnapshotDeliveryState {
    struct Pending {
        let id: String
        var revision: UInt64
        let fingerprint: [UInt8]
        let text: String
        let detail: SnapshotVisualDetail?
        let attemptedAt: Date
    }
    private(set) var pending: Pending?
    private(set) var previous: [UInt8]?
    private(set) var previousText = ""
    private(set) var previousDetail: SnapshotVisualDetail?
    private(set) var lastSavedAt = Date.distantPast
    private(set) var lastAttemptAt = Date.distantPast
    private var retryAfter = Date.distantPast
    private var failures = 0

    private mutating func failure(at now: Date) {
        failures = min(5, failures + 1)
        retryAfter = now.addingTimeInterval(min(60, 5 * pow(2, Double(failures - 1))))
    }
    mutating func canAttempt(revision: UInt64, at now: Date) -> Bool {
        if let pending, pending.revision != revision {
            self.pending = nil
        } else if let pending, now.timeIntervalSince(pending.attemptedAt) >= 45 {
            self.pending = nil
            failure(at: now)
        }
        return pending == nil && now >= retryAfter && now.timeIntervalSince(lastAttemptAt) >= 5
    }
    mutating func stage(id: String, revision: UInt64, fingerprint: [UInt8], text: String, at now: Date, detail: SnapshotVisualDetail? = nil) -> Bool {
        guard canAttempt(revision: revision, at: now) else { return false }
        pending = Pending(id: id, revision: revision, fingerprint: fingerprint, text: text, detail: detail, attemptedAt: now)
        lastAttemptAt = now
        return true
    }
    mutating func rebasePending(from oldRevision: UInt64, to newRevision: UInt64) {
        guard pending?.revision == oldRevision else { return }
        pending?.revision = newRevision
    }
    @discardableResult
    mutating func acknowledge(id: String, success: Bool, revision: UInt64, at now: Date) -> Bool {
        guard let pending, pending.id == id, pending.revision == revision else { return false }
        self.pending = nil
        if success {
            previous = pending.fingerprint; previousText = pending.text; previousDetail = pending.detail
            lastSavedAt = now; failures = 0; retryAfter = .distantPast
        } else { failure(at: now) }
        return true
    }
}

enum SnapshotCaptureLane: CaseIterable { case incoming, selected }

struct SnapshotScanSchedule {
    private var selectNext = false
    mutating func next(mode: Int, hasSelection: Bool) -> SnapshotCaptureLane {
        if mode == 1 { return .selected }
        guard mode == 2, hasSelection else { return .incoming }
        defer { selectNext.toggle() }
        return selectNext ? .selected : .incoming
    }
}

struct SnapshotLaneHistory {
    var targetKey = ""
    var delivery = SnapshotDeliveryState()
}

// Exactly two histories at most. Switching source does not invalidate the other
// source's in-flight upload or make its unchanged page appear new.
struct SnapshotHistories {
    private var incoming = SnapshotLaneHistory()
    private var selected = SnapshotLaneHistory()
    subscript(_ lane: SnapshotCaptureLane) -> SnapshotLaneHistory {
        get { lane == .incoming ? incoming : selected }
        set { if lane == .incoming { incoming = newValue } else { selected = newValue } }
    }
    mutating func useTarget(_ key: String, lane: SnapshotCaptureLane) {
        guard self[lane].targetKey != key else { return }
        self[lane] = SnapshotLaneHistory(targetKey: key)
    }
    mutating func clear(_ lane: SnapshotCaptureLane) { self[lane] = SnapshotLaneHistory() }
    mutating func selectionChanged(mode: Int, from oldRevision: UInt64, to newRevision: UInt64) {
        // A picker changes only the selected lane. Keep already-emitted incoming
        // uploads acknowledgeable, without carrying anything across pause/off.
        if mode == 2 { incoming.delivery.rebasePending(from: oldRevision, to: newRevision) }
        clear(.selected)
    }
    @discardableResult
    mutating func acknowledge(id: String, success: Bool, revision: UInt64, at now: Date) -> Bool {
        for lane in SnapshotCaptureLane.allCases {
            if self[lane].delivery.acknowledge(id: id, success: success, revision: revision, at: now) { return true }
        }
        return false
    }
}

// A detailed, bounded in-memory image signature distinguishes text edits from
// low-contrast codec noise. OCR changes alone are not evidence of a new slide.
struct SnapshotVisualDetail {
    let width: Int
    let height: Int
    let pixels: [UInt8]
    func changed(from previous: SnapshotVisualDetail?) -> Bool {
        guard let previous else { return true }
        guard width == previous.width, height == previous.height, pixels.count == previous.pixels.count else { return true }
        var count = 0
        for (left, right) in zip(pixels, previous.pixels) where abs(Int(left) - Int(right)) > 32 {
            count += 1
            if count >= 8 { return true }
        }
        return false
    }
}

struct SnapshotOCRResult {
    let text: String
    let failed: Bool
}

// No calls to these helpers request TCC access or capture user pixels.
enum SnapshotImages {
    static func sharedContent(_ image: CGImage, region: CGRect?, window: CGRect) -> CGImage? {
        guard let region else { return image } // Explicitly picked single window.
        guard let crop = SnapshotRules.pixelCrop(region: region, window: window, width: image.width, height: image.height) else { return nil }
        return image.cropping(to: crop)
    }
    static func readText(_ image: CGImage, recognize: (CGImage) throws -> String = ocr) -> SnapshotOCRResult {
        do { return SnapshotOCRResult(text: SnapshotRules.bounded(try recognize(image), limit: 20_000), failed: false) }
        catch { return SnapshotOCRResult(text: "", failed: true) }
    }
    static func resize(_ image: CGImage, longest: Int) -> CGImage? {
        let factor = min(1, Double(longest) / Double(max(image.width, image.height)))
        let width = max(1, Int(Double(image.width) * factor)), height = max(1, Int(Double(image.height) * factor))
        guard let context = CGContext(data: nil, width: width, height: height, bitsPerComponent: 8, bytesPerRow: width * 4, space: CGColorSpaceCreateDeviceRGB(), bitmapInfo: CGImageAlphaInfo.noneSkipLast.rawValue) else { return nil }
        context.interpolationQuality = .high
        context.draw(image, in: CGRect(x: 0, y: 0, width: width, height: height))
        return context.makeImage()
    }
    static func grayscale(_ image: CGImage) -> [UInt8] {
        var bytes = [UInt8](repeating: 0, count: 64 * 40)
        bytes.withUnsafeMutableBytes { buffer in
            guard let context = CGContext(data: buffer.baseAddress, width: 64, height: 40, bitsPerComponent: 8, bytesPerRow: 64, space: CGColorSpaceCreateDeviceGray(), bitmapInfo: CGImageAlphaInfo.none.rawValue) else { return }
            context.interpolationQuality = .low
            context.draw(image, in: CGRect(x: 0, y: 0, width: 64, height: 40))
        }
        return bytes
    }
    static func visualDetail(_ image: CGImage) -> SnapshotVisualDetail {
        let factor = min(1, 960 / Double(max(image.width, image.height)))
        let width = max(1, Int(Double(image.width) * factor)), height = max(1, Int(Double(image.height) * factor))
        var bytes = [UInt8](repeating: 0, count: width * height)
        bytes.withUnsafeMutableBytes { buffer in
            guard let context = CGContext(data: buffer.baseAddress, width: width, height: height, bitsPerComponent: 8, bytesPerRow: width, space: CGColorSpaceCreateDeviceGray(), bitmapInfo: CGImageAlphaInfo.none.rawValue) else { return }
            context.interpolationQuality = .high
            context.draw(image, in: CGRect(x: 0, y: 0, width: width, height: height))
        }
        return SnapshotVisualDetail(width: width, height: height, pixels: bytes)
    }
    static func jpeg(_ image: CGImage, limit: Int) -> Data? {
        var current = image
        for _ in 0..<5 {
            for quality in [0.8, 0.6, 0.4, 0.25] {
                let data = NSMutableData()
                guard let destination = CGImageDestinationCreateWithData(data, UTType.jpeg.identifier as CFString, 1, nil) else { return nil }
                CGImageDestinationAddImage(destination, current, [kCGImageDestinationLossyCompressionQuality: quality] as CFDictionary)
                if CGImageDestinationFinalize(destination), data.length <= limit { return data as Data }
            }
            guard let smaller = resize(current, longest: Int(Double(max(current.width, current.height)) * 0.75)) else { return nil }
            current = smaller
        }
        return nil
    }
    static func ocr(_ image: CGImage) throws -> String {
        let request = VNRecognizeTextRequest()
        request.recognitionLevel = .accurate
        request.usesLanguageCorrection = false
        // App locale can otherwise constrain Vision to Korean and omit English
        // numbers/headings on mixed slides. Explicitly include supported meeting
        // scripts; unsupported scripts remain visible in the saved image.
        let supported = try request.supportedRecognitionLanguages()
        let languages = ["ko-KR", "en-US", "ru-RU", "vi-VN"].filter { supported.contains($0) }
        if !languages.isEmpty { request.recognitionLanguages = languages }
        request.automaticallyDetectsLanguage = false
        try VNImageRequestHandler(cgImage: image).perform([request])
        return SnapshotRules.bounded((request.results ?? []).compactMap { $0.topCandidates(1).first?.string }.joined(separator: "\n"), limit: 20_000)
    }
}

private struct SnapshotTarget {
    let filter: SCContentFilter
    let key: String
    let appName: String
    let windowTitle: String
    let windowFrame: CGRect
    let region: CGRect?
    let pid: pid_t?
    let bundle: String?
}

private final class ScreenSnapshots: NSObject, @unchecked Sendable {
    static let shared = ScreenSnapshots()
    private let queue = DispatchQueue(label: "dev.local.yeoul.snapshots", qos: .utility)
    private let lock = NSRecursiveLock()
    private var callback: ScreenSnapshotCallback?
    private var enabled = false
    private var active = false
    private var mode = 0
    private var generation: UInt64 = 0
    private var timer: DispatchSourceTimer?
    private var busy = false // queue confined, including completion of invalidated jobs
    private var selected: SnapshotTarget?
    private var pickerObserver: AnyObject?
    private var pickerRequestRevision: UInt64?
    private var lastStatus = ""
    private var histories = SnapshotHistories()
    private var schedule = SnapshotScanSchedule()
    private var slackAccessibility: (element: AXUIElement, pid: pid_t, previous: Bool?, changed: Bool)?


    func setCallback(_ value: ScreenSnapshotCallback?) { lock.lock(); callback = value; lastStatus = ""; lock.unlock(); refresh() }
    private func state() -> (Bool, Int, UInt64, SnapshotLifecycle) {
        lock.lock(); defer { lock.unlock() }
        return (enabled && active, mode, generation, SnapshotRules.lifecycle(enabled: enabled, active: active))
    }
    private func valid(_ revision: UInt64) -> Bool {
        lock.lock(); defer { lock.unlock() }
        return SnapshotRules.acceptsCapture(enabled: enabled, active: active, expected: revision, current: generation)
    }
    private func invalidate() { generation &+= 1 }
    func setEnabled(_ value: Bool) {
        lock.lock(); let changed = enabled != value
        if changed { enabled = value; invalidate() }; lock.unlock()
        if changed && !value {
            queue.async { self.selected = nil; self.pickerRequestRevision = nil; self.resetHistory() }
            deactivatePicker()
        }
        refresh()
    }
    func setActive(_ value: Bool) {
        lock.lock(); if active != value { active = value; invalidate() }; lock.unlock()
        if !value { queue.async { self.resetHistory() } }
        refresh()
    }
    func setMode(_ value: Int) {
        lock.lock(); let changed = mode != value; if changed { mode = value; invalidate() }; lock.unlock()
        if changed { queue.async { self.selected = nil; self.resetHistory() }; deactivatePicker() }
        refresh()
    }
    private func emit(_ body: [String: Any], revision: UInt64? = nil) {
        // Hold through callback: disable/pause waits only for this tiny synchronous
        // memory copy, so no stale snapshot can escape after it returns.
        lock.lock(); defer { lock.unlock() }
        if let revision, !SnapshotRules.acceptsCapture(enabled: enabled, active: active, expected: revision, current: generation) { return }
        guard let callback, let data = try? JSONSerialization.data(withJSONObject: body), let text = String(data: data, encoding: .utf8) else { return }
        text.withCString { callback($0) }
    }
    private func status(_ state: String, _ message: String, revision: UInt64? = nil) {
        lock.lock(); defer { lock.unlock() }
        if let revision, !SnapshotRules.acceptsCapture(enabled: enabled, active: active, expected: revision, current: generation) { return }
        let modeName = mode == 2 ? "both" : (mode == 0 ? "auto" : "selected")
        let key = "\(state):\(message):\(modeName)"
        guard lastStatus != key else { return }
        lastStatus = key
        emit(["type": "screen.status", "state": state, "message": message, "mode": modeName], revision: revision)
    }
    private func resetHistory() { histories = SnapshotHistories(); schedule = SnapshotScanSchedule() }
    private func invalidateSelection() {
        lock.lock()
        let oldRevision = generation
        invalidate()
        let newRevision = generation, currentMode = mode
        lock.unlock()
        histories.selectionChanged(mode: currentMode, from: oldRevision, to: newRevision)
    }
    func acknowledge(_ id: String, success: Bool) {
        queue.async {
            let current = self.state()
            guard current.0 else { return }
            self.histories.acknowledge(id: id, success: success, revision: current.2, at: Date())
        }
    }
    private func refresh() {
        queue.async { [self] in
            let current = self.state()
            if !current.0 {
                self.restoreSlackAccessibility()
                self.timer?.cancel(); self.timer = nil
                if current.3 == .disabled {
                    self.status("off", "공유 화면 캡처가 꺼져 있습니다.")
                    self.deactivatePicker(onlyWhenDisabled: true)
                } else {
                    self.status("waiting", self.selected == nil ? "회의 시작을 기다리는 중입니다. 캡처할 창을 미리 선택할 수 있습니다." : "창을 선택했습니다. 회의를 시작하면 캡처합니다.")
                }
                return
            }
            guard #available(macOS 14.0, *) else {
                self.status("error", "공유 화면 캡처는 macOS 14 이상에서 사용할 수 있습니다.", revision: current.2); return
            }
            if self.timer == nil {
                let timer = DispatchSource.makeTimerSource(queue: self.queue)
                timer.schedule(deadline: .now(), repeating: 3)
                timer.setEventHandler { [weak owner = self] in owner?.scan() }
                self.timer = timer; timer.resume()
            }
        }
    }
    private func deactivatePicker(onlyWhenDisabled: Bool = false) {
        DispatchQueue.main.async {
            // A queued idle refresh must not close a picker opened after enable.
            if onlyWhenDisabled && self.state().3 != .disabled { return }
            if #available(macOS 14.0, *) { SCContentSharingPicker.shared.isActive = false }
        }
    }
    func requestPermissions() {
        // Called ONLY by an explicit user button. Never request while scanning.
        DispatchQueue.main.async {
            _ = AXIsProcessTrustedWithOptions([kAXTrustedCheckOptionPrompt.takeUnretainedValue() as String: true] as CFDictionary)
            _ = CGRequestScreenCaptureAccess()
            self.refresh()
        }
    }
    func showPicker() {
        let current = state()
        guard current.1 == 1 || current.1 == 2 else { status("waiting", "창 선택 또는 양쪽 캡처 모드를 먼저 선택해 주세요."); return }
        queue.async { self.pickerRequestRevision = current.2 }
        guard #available(macOS 14.0, *) else { status("error", "창 선택은 macOS 14 이상에서 사용할 수 있습니다."); return }
        DispatchQueue.main.async {
            let picker = SCContentSharingPicker.shared
            if self.pickerObserver == nil {
                let observer = SnapshotPickerObserver(owner: self)
                self.pickerObserver = observer; picker.add(observer)
            }
            var config = SCContentSharingPickerConfiguration()
            config.allowedPickerModes = [.singleWindow]
            config.excludedBundleIDs = [Bundle.main.bundleIdentifier ?? "dev.local.yeoul-captions"]
            config.allowsChangingSelectedContent = false
            picker.defaultConfiguration = config
            picker.isActive = true
            picker.present(using: .window)
        }
    }
    @available(macOS 14.0, *)
    fileprivate func picked(_ filter: SCContentFilter) {
        queue.async {
            guard self.pickerRequestRevision == self.state().2 else { return }
            guard (self.state().1 == 1 || self.state().1 == 2), filter.style == .window else {
                self.status("waiting", "창 선택 모드에서 캡처할 창 하나를 선택해 주세요."); return
            }
            self.pickerRequestRevision = nil
            var app = "선택한 창", title = "사용자가 선택한 창"
            if #available(macOS 15.2, *) {
                guard filter.includedWindows.count == 1, let window = filter.includedWindows.first,
                      window.owningApplication?.bundleIdentifier != Bundle.main.bundleIdentifier else {
                    self.status("error", "여울을 제외한 창 하나만 선택해 주세요."); return
                }
                app = window.owningApplication?.applicationName ?? app; title = window.title ?? title
            }
            self.invalidateSelection()
            self.selected = SnapshotTarget(filter: filter, key: UUID().uuidString, appName: app, windowTitle: title, windowFrame: filter.contentRect, region: nil, pid: nil, bundle: nil)
            self.status("selected", self.state().1 == 2 ? "상대 공유 화면과 선택한 내 창을 번갈아 캡처합니다. 내 창은 공유 종료를 자동 감지하지 않으며 끄거나 회의를 끝낼 때까지 캡처합니다." : "선택한 창을 캡처합니다. 공유 종료는 자동 감지하지 않으며 끄거나 회의를 끝낼 때까지 캡처합니다.")
            self.refresh()
        }
    }
    fileprivate func pickerCancelled() {
        queue.async {
            self.invalidateSelection()
            self.selected = nil; self.pickerRequestRevision = nil
            self.status("waiting", self.state().1 == 2 ? "내 창 선택을 취소했습니다. 상대 공유 화면 자동 캡처는 계속합니다." : "창 선택을 취소했습니다. 캡처할 창을 다시 선택해 주세요.")
        }
    }
    fileprivate func pickerFailed() { status("error", "창 선택을 열지 못했습니다. macOS 화면 기록 권한을 확인해 주세요.") }

    private func scan() {
        let current = state()
        guard current.0, !busy else { return }
        guard #available(macOS 14.0, *) else { return }
        let lane = schedule.next(mode: current.1, hasSelection: selected != nil)
        if lane == .selected {
            if current.1 == 1 { restoreSlackAccessibility() }
            guard let selected else { status("waiting", "캡처할 창을 선택해 주세요.", revision: current.2); return }
            begin(selected, lane: .selected, revision: current.2); return
        }
        guard CGPreflightScreenCaptureAccess() else { status("permission", "자동 캡처를 사용하려면 화면 및 시스템 오디오 기록 권한을 허용해 주세요.", revision: current.2); return }
        guard AXIsProcessTrusted() else { status("permission", "공유 영역 자동 감지를 사용하려면 손쉬운 사용 권한을 허용해 주세요. 창 선택 모드도 사용할 수 있습니다.", revision: current.2); return }
        busy = true
        SCShareableContent.getExcludingDesktopWindows(true, onScreenWindowsOnly: true) { content, _ in
            self.queue.async {
                guard self.valid(current.2) else { self.busy = false; return }
                guard let content else { self.busy = false; self.status("error", "회의 창을 확인하지 못했습니다. 화면 기록 권한을 확인해 주세요.", revision: current.2); return }
                if let target = self.automaticTarget(content.windows) {
                    self.busy = false; self.begin(target, lane: .incoming, revision: current.2)
                } else {
                    self.busy = false
                    let message: String
                    if current.1 == 2 {
                        message = self.selected == nil ? "상대 공유 화면을 기다리는 중입니다. 내 공유 창도 선택해 주세요." : "상대 공유 화면을 기다리는 중입니다. 선택한 내 창의 변경 캡처는 계속합니다."
                    } else { message = "Teams · Webex · Slack의 공유 콘텐츠를 기다리는 중입니다. 감지되지 않으면 창을 직접 선택해 주세요." }
                    self.status("waiting", message, revision: current.2)
                }
            }
        }
    }
    private func automaticTarget(_ windows: [SCWindow]) -> SnapshotTarget? {
        // Only enumerate AX trees of allowlisted meeting processes, never other apps.
        let eligible = windows.filter { window in
            guard let app = window.owningApplication else { return false }
            return window.isOnScreen && window.windowLayer == 0 && window.frame.width >= 400 && window.frame.height >= 250 && SnapshotRules.meetingBundles.contains(app.bundleIdentifier)
        }
        for window in eligible {
            guard let app = window.owningApplication else { continue }
            let ax = AXUIElementCreateApplication(app.processID)
            AXUIElementSetMessagingTimeout(ax, 0.15)
            if app.bundleIdentifier == "com.tinyspeck.slackmacgap" { prepareSlackAccessibility(ax, pid: app.processID) }
            guard let axWindows = attribute(ax, kAXWindowsAttribute) as? [AXUIElement] else { continue }
            for axWindow in axWindows {
                guard let frame = axFrame(axWindow), abs(frame.minX - window.frame.minX) < 8, abs(frame.minY - window.frame.minY) < 8, abs(frame.width - window.frame.width) < 16, abs(frame.height - window.frame.height) < 16 else { continue }
                let nodes = candidates(axWindow, bundle: app.bundleIdentifier)
                guard let region = SnapshotRules.sharedRegion(bundle: app.bundleIdentifier, window: window.frame, nodes: nodes) else { continue }
                return SnapshotTarget(filter: SCContentFilter(desktopIndependentWindow: window), key: SnapshotRules.targetIdentity(windowID: window.windowID, bundle: app.bundleIdentifier, pid: app.processID), appName: app.applicationName, windowTitle: window.title ?? "회의 공유 화면", windowFrame: window.frame, region: region, pid: app.processID, bundle: app.bundleIdentifier)
            }
        }
        return nil
    }
    private func prepareSlackAccessibility(_ element: AXUIElement, pid: pid_t) {
        guard slackAccessibility?.pid != pid else { return }
        restoreSlackAccessibility()
        let previous = attribute(element, "AXManualAccessibility") as? Bool
        let changed = previous != true && AXUIElementSetAttributeValue(element, "AXManualAccessibility" as CFString, kCFBooleanTrue) == .success
        slackAccessibility = (element, pid, previous, changed)
    }
    private func restoreSlackAccessibility() {
        guard let state = slackAccessibility else { return }
        slackAccessibility = nil
        // Never guess a previous setting or disable an existing assistive client.
        if state.changed, let previous = state.previous {
            _ = AXUIElementSetAttributeValue(state.element, "AXManualAccessibility" as CFString, previous ? kCFBooleanTrue : kCFBooleanFalse)
        }
    }
    private func attribute(_ element: AXUIElement, _ name: String) -> CFTypeRef? {
        var result: CFTypeRef?
        return AXUIElementCopyAttributeValue(element, name as CFString, &result) == .success ? result : nil
    }
    private func axFrame(_ element: AXUIElement) -> CGRect? {
        guard let position = attribute(element, kAXPositionAttribute), CFGetTypeID(position) == AXValueGetTypeID(),
              let size = attribute(element, kAXSizeAttribute), CFGetTypeID(size) == AXValueGetTypeID() else { return nil }
        var point = CGPoint.zero, dimensions = CGSize.zero
        guard AXValueGetValue(position as! AXValue, .cgPoint, &point), AXValueGetValue(size as! AXValue, .cgSize, &dimensions) else { return nil }
        return CGRect(origin: point, size: dimensions)
    }
    private func candidates(_ root: AXUIElement, bundle: String) -> [SnapshotAXCandidate] {
        var output: [SnapshotAXCandidate] = [], pending: [(AXUIElement, Int)] = [(root, 0)], count = 0
        let deadline = Date().addingTimeInterval(0.8)
        let slack = bundle == "com.tinyspeck.slackmacgap"
        while let (node, depth) = pending.popLast(), count < 1_200, Date() < deadline {
            count += 1
            let role = attribute(node, kAXRoleAttribute) as? String ?? ""
            let frame = axFrame(node)
            let large = frame.map { $0.width >= 320 && $0.height >= 180 } ?? false
            let viewerControl = slack && ["AXGroup", "AXToolbar", "AXButton"].contains(role)
            if large || viewerControl {
                let label = [kAXTitleAttribute, kAXDescriptionAttribute, kAXHelpAttribute, kAXIdentifierAttribute].compactMap { attribute(node, $0) as? String }.joined(separator: " ")
                if !label.isEmpty { output.append(SnapshotAXCandidate(role: role, label: String(label.prefix(2_000)), frame: frame ?? .zero)) }
            }
            if depth < 32, let children = attribute(node, kAXChildrenAttribute) as? [AXUIElement] {
                pending.append(contentsOf: children.prefix(200).map { ($0, depth + 1) })
            }
        }
        return output
    }
    @available(macOS 14.0, *)
    private func begin(_ target: SnapshotTarget, lane: SnapshotCaptureLane, revision: UInt64) {
        guard valid(revision), !busy else { return }
        histories.useTarget(target.key, lane: lane)
        busy = true
        let message: String
        if state().1 == 2 {
            message = selected == nil ? "상대 공유 콘텐츠를 캡처합니다. 내 공유 창도 선택해 주세요." : "상대 공유 화면과 선택한 내 창의 변경된 화면을 번갈아 캡처합니다."
        } else { message = lane == .incoming ? "공유 콘텐츠의 변경된 화면만 캡처합니다." : "선택한 창의 변경된 화면을 캡처합니다." }
        status("capturing", message, revision: revision)
        take(target, revision: revision) { first, _ in
            guard let first else { self.busy = false; return }
            let fingerprint = SnapshotImages.grayscale(first)
            self.queue.asyncAfter(deadline: .now() + 0.5) {
                guard self.valid(revision) else { self.busy = false; return }
                self.take(target, revision: revision) { second, capturedAt in
                    defer { self.busy = false }
                    guard let second, self.valid(revision) else { return }
                    let secondFingerprint = SnapshotImages.grayscale(second)
                    let stability = SnapshotRules.difference(fingerprint, secondFingerprint)
                    guard stability <= 0.025 else { return }
                    // Do not gate OCR on a downsampled visual difference. A changed
                    // number on an otherwise static slide is still new evidence.
                    let ocr = SnapshotImages.readText(second)
                    if ocr.failed {
                        self.status("error", "화면의 글자를 읽지 못했습니다. 화면 이미지는 글자 없이 저장합니다.", revision: revision)
                    }
                    let detail = SnapshotImages.visualDetail(second)
                    let now = Date()
                    guard self.valid(revision), self.histories[lane].delivery.canAttempt(revision: revision, at: now),
                          SnapshotRules.shouldSave(previous: self.histories[lane].delivery.previous, previousText: self.histories[lane].delivery.previousText, next: secondFingerprint, text: ocr.text, stableDifference: stability, elapsed: now.timeIntervalSince(self.histories[lane].delivery.lastSavedAt), textVisualChanged: detail.changed(from: self.histories[lane].delivery.previousDetail)) else { return }
                    guard let full = SnapshotImages.jpeg(second, limit: 512 * 1024), let thumbImage = SnapshotImages.resize(second, longest: 360), let thumb = SnapshotImages.jpeg(thumbImage, limit: 96 * 1024) else {
                        self.status("error", "공유 화면을 제한 크기로 압축하지 못했습니다.", revision: revision); return
                    }
                    guard let encodedSource = CGImageSourceCreateWithData(full as CFData, nil),
                          let encodedImage = CGImageSourceCreateImageAtIndex(encodedSource, 0, nil) else { return }
                    let captureID = UUID().uuidString
                    guard self.valid(revision), self.histories[lane].delivery.stage(id: captureID, revision: revision, fingerprint: secondFingerprint, text: ocr.text, at: Date(), detail: detail) else { return }
                    self.emit(["type": "screen.snapshot", "capture_id": captureID, "captured_at": capturedAt, "app_name": SnapshotRules.bounded(target.appName, limit: 128), "window_title": SnapshotRules.windowTitle(target.windowTitle, mode: self.state().1, lane: lane), "ocr_text": ocr.text, "jpeg_base64": full.base64EncodedString(), "thumbnail_base64": thumb.base64EncodedString(), "width": encodedImage.width, "height": encodedImage.height], revision: revision)
                }
            }
        }
    }
    private func targetStillValid(_ target: SnapshotTarget) -> Bool {
        if let pid = target.pid, let bundle = target.bundle, let region = target.region {
            let app = AXUIElementCreateApplication(pid)
            AXUIElementSetMessagingTimeout(app, 0.15)
            guard let windows = attribute(app, kAXWindowsAttribute) as? [AXUIElement],
                  windows.contains(where: { node in
                      guard let frame = axFrame(node), abs(frame.minX - target.windowFrame.minX) < 8, abs(frame.minY - target.windowFrame.minY) < 8, abs(frame.width - target.windowFrame.width) < 16, abs(frame.height - target.windowFrame.height) < 16,
                            let current = SnapshotRules.sharedRegion(bundle: bundle, window: frame, nodes: candidates(node, bundle: bundle)) else { return false }
                      return abs(current.minX - region.minX) < 4 && abs(current.minY - region.minY) < 4 && abs(current.width - region.width) < 8 && abs(current.height - region.height) < 8
                  }) else { return false }
        }
        return true
    }
    @available(macOS 14.0, *)
    private func take(_ target: SnapshotTarget, revision: UInt64, completion: @escaping (CGImage?, TimeInterval) -> Void) {
        guard valid(revision) else { completion(nil, 0); return }
        // Before each capture, revalidate AX share evidence. A stopped share never
        // becomes a screenshot of the gallery that replaced it in the same window.
        guard targetStillValid(target) else { completion(nil, 0); return }
        let config = SCStreamConfiguration()
        let frame = target.filter.contentRect
        let scale = min(2, 1920 / max(1, max(frame.width, frame.height)))
        config.width = max(1, Int(frame.width * scale)); config.height = max(1, Int(frame.height * scale))
        config.showsCursor = false; config.capturesAudio = false
        config.ignoreShadowsSingleWindow = true
        config.scalesToFit = true; config.preservesAspectRatio = false
        SCScreenshotManager.captureImage(contentFilter: target.filter, configuration: config) { image, _ in
            let acquiredAt = Date().timeIntervalSince1970
            self.queue.async {
                guard self.valid(revision) else { completion(nil, 0); return }
                guard let image else {
                    if target.region == nil { self.selected = nil; self.histories.clear(.selected) }
                    self.status("waiting", "선택한 창을 캡처할 수 없습니다. 창이 열려 있는지 확인하고 다시 선택해 주세요.", revision: revision)
                    completion(nil, 0); return
                }
                guard self.targetStillValid(target), self.valid(revision) else { completion(nil, 0); return }
                guard let safe = SnapshotImages.sharedContent(image, region: target.region, window: target.windowFrame) else { completion(nil, 0); return }
                completion(SnapshotImages.resize(safe, longest: 1920), acquiredAt)
            }
        }
    }
}

@available(macOS 14.0, *)
private final class SnapshotPickerObserver: NSObject, SCContentSharingPickerObserver {
    weak var owner: ScreenSnapshots?
    init(owner: ScreenSnapshots) { self.owner = owner }
    func contentSharingPicker(_ picker: SCContentSharingPicker, didCancelFor stream: SCStream?) { owner?.pickerCancelled() }
    func contentSharingPicker(_ picker: SCContentSharingPicker, didUpdateWith filter: SCContentFilter, for stream: SCStream?) { owner?.picked(filter) }
    func contentSharingPickerStartDidFailWithError(_ error: Error) { owner?.pickerFailed() }
}

@_cdecl("screen_set_callback")
public func screenSetCallback(_ callback: ScreenSnapshotCallback?) { ScreenSnapshots.shared.setCallback(callback) }
@_cdecl("screen_set_enabled")
public func screenSetEnabled(_ value: Int32) { ScreenSnapshots.shared.setEnabled(value != 0) }
@_cdecl("screen_set_active")
public func screenSetActive(_ value: Int32) { ScreenSnapshots.shared.setActive(value != 0) }
@_cdecl("screen_set_mode")
public func screenSetMode(_ value: Int32) { ScreenSnapshots.shared.setMode(value == 2 ? 2 : (value == 1 ? 1 : 0)) }
@_cdecl("screen_show_picker")
public func screenShowPicker() { ScreenSnapshots.shared.showPicker() }
@_cdecl("screen_request_permissions")
public func screenRequestPermissions() { ScreenSnapshots.shared.requestPermissions() }

@_cdecl("screen_ack_snapshot")
public func screenAckSnapshot(_ captureID: UnsafePointer<CChar>?, _ success: Int32) {
    guard let captureID else { return }
    // Copy the caller-owned string before crossing onto the native queue.
    ScreenSnapshots.shared.acknowledge(String(cString: captureID), success: success != 0)
}
