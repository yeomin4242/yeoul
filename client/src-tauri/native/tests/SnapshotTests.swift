import CoreText

@main
struct SnapshotTests {
    static func main() throws {
        var count = 0
        func check(_ title: String, _ condition: @autoclosure () -> Bool) {
            precondition(condition(), title)
            count += 1; print("PASS \(title)")
        }
        check("disabled idle closes picker and stops capture", SnapshotRules.lifecycle(enabled: false, active: false) == .disabled)
        check("disabled live closes picker and stops capture", SnapshotRules.lifecycle(enabled: false, active: true) == .disabled)
        check("enabled before meeting waits with picker available", SnapshotRules.lifecycle(enabled: true, active: false) == .waiting)
        check("enabled live meeting runs capture", SnapshotRules.lifecycle(enabled: true, active: true) == .running)
        var scanSchedule = SnapshotScanSchedule()
        check("auto mode retains incoming-only scan", scanSchedule.next(mode: 0, hasSelection: true) == .incoming)
        check("selected mode retains explicit-window-only scan", scanSchedule.next(mode: 1, hasSelection: true) == .selected)
        check("both mode starts incoming scan", scanSchedule.next(mode: 2, hasSelection: true) == .incoming)
        check("both mode alternates selected scan", scanSchedule.next(mode: 2, hasSelection: true) == .selected)
        check("both mode returns to incoming scan", scanSchedule.next(mode: 2, hasSelection: true) == .incoming)
        var withoutOwnSelection = SnapshotScanSchedule()
        check("both without own selection still scans incoming", withoutOwnSelection.next(mode: 2, hasSelection: false) == .incoming && withoutOwnSelection.next(mode: 2, hasSelection: false) == .incoming)
        check("both can begin alternating after own selection", withoutOwnSelection.next(mode: 2, hasSelection: true) == .incoming && withoutOwnSelection.next(mode: 2, hasSelection: true) == .selected)
        check("both own source title is visible", SnapshotRules.windowTitle("Quarterly slides", mode: 2, lane: .selected).hasPrefix("내 공유 창 · "))
        check("both incoming source title is visible", SnapshotRules.windowTitle("Quarterly slides", mode: 2, lane: .incoming).hasPrefix("상대 공유 · "))
        check("single source title remains compatible", SnapshotRules.windowTitle("Quarterly slides", mode: 1, lane: .selected) == "Quarterly slides")
        check("source prefix included within server title limit", SnapshotRules.windowTitle(String(repeating: "👨‍👩‍👧‍👦", count: 600), mode: 2, lane: .selected).unicodeScalars.count == 512)
        let window = CGRect(x: -1200, y: 40, width: 1000, height: 800)
        let shared = CGRect(x: -1180, y: 140, width: 800, height: 550)
        func node(_ role: String, _ label: String, _ frame: CGRect = CGRect(x: -1180, y: 140, width: 800, height: 550)) -> SnapshotAXCandidate { .init(role: role, label: label, frame: frame) }
        func node(_ label: String, _ frame: CGRect = CGRect(x: -1180, y: 140, width: 800, height: 550)) -> SnapshotAXCandidate { node("AXGroup", label, frame) }
        for bundle in ["com.microsoft.teams2", "com.microsoft.teams", "com.cisco.webexmeetings", "com.cisco.webex", "com.tinyspeck.slackmacgap"] {
            check("allowlisted \(bundle) shared content", SnapshotRules.sharedRegion(bundle: bundle, window: window, nodes: [node("Shared content")]) == shared)
        }
        let liveSlackFlat = [SnapshotAXCandidate(role: "AXGroup", label: "허들 기본 작업", frame: .zero), SnapshotAXCandidate(role: "AXToolbar", label: "화면 공유 Zoom 제어", frame: .zero), SnapshotAXCandidate(role: "AXButton", label: "크게 보기", frame: shared)]
        check("live Slack video is a sibling of the header group", SnapshotRules.sharedRegion(bundle: "com.tinyspeck.slackmacgap", window: window, nodes: liveSlackFlat) == shared)
        check("Slack video without zoom controls rejected", SnapshotRules.sharedRegion(bundle: "com.tinyspeck.slackmacgap", window: window, nodes: [liveSlackFlat[0],liveSlackFlat[2]]) == nil)
        check("Slack video without Huddle header rejected", SnapshotRules.sharedRegion(bundle: "com.tinyspeck.slackmacgap", window: window, nodes: [liveSlackFlat[1],liveSlackFlat[2]]) == nil)
        check("Slack share toolbar never substitutes for video", SnapshotRules.sharedRegion(bundle: "com.tinyspeck.slackmacgap", window: window, nodes: Array(liveSlackFlat.prefix(2)) + [node("AXButton", "화면 공유 중단")]) == nil)
        check("Slack participant cell never substitutes for video", SnapshotRules.sharedRegion(bundle: "com.tinyspeck.slackmacgap", window: window, nodes: Array(liveSlackFlat.prefix(2)) + [node("AXCell", "프로필 보기")]) == nil)
        check("ambiguous Slack video canvases rejected", SnapshotRules.sharedRegion(bundle: "com.tinyspeck.slackmacgap", window: window, nodes: liveSlackFlat + [node("AXButton", "크게 보기", CGRect(x: -1100,y: 240,width: 400,height: 200))]) == nil)
        check("Slack whole window is never a video crop", SnapshotRules.sharedRegion(bundle: "com.tinyspeck.slackmacgap", window: window, nodes: Array(liveSlackFlat.prefix(2)) + [node("AXButton", "크게 보기", window)]) == nil)
        check("Slack viewer evidence cannot promote a Teams button", SnapshotRules.sharedRegion(bundle: "com.microsoft.teams2", window: window, nodes: liveSlackFlat) == nil)
        check("Teams live Korean shared-by label", SnapshotRules.sharedRegion(bundle: "com.microsoft.teams2", window: window, nodes: [node("민영재 님이 공유한 콘텐츠")]) == shared)
        let liveWindow = CGRect(x: 0, y: 0, width: 1344, height: 840)
        let liveViewer = CGRect(x: 3, y: 131, width: 1338, height: 706)
        let liveContent = CGRect(x: 3, y: 131, width: 1098, height: 706)
        let liveOuter = node("AXGroup", "공유 콘텐츠 보기", liveViewer)
        let liveInner = node("AXMenuItem", "민영재 님이 공유한 콘텐츠", liveContent)
        check("Teams live crop excludes adjacent gallery", SnapshotRules.sharedRegion(bundle: "com.microsoft.teams2", window: liveWindow, nodes: [liveOuter, liveInner]) == liveContent)
        check("Teams viewer without content never captures gallery", SnapshotRules.sharedRegion(bundle: "com.microsoft.teams2", window: liveWindow, nodes: [liveOuter]) == nil)
        check("generic share menu item is not video content", SnapshotRules.sharedRegion(bundle: "com.microsoft.teams2", window: window, nodes: [node("AXMenuItem", "Shared content")]) == nil)
        check("installed Webex app shared content", SnapshotRules.sharedRegion(bundle: "Cisco-Systems.Spark", window: window, nodes: [node("Presentation content")]) == shared)
        check("Korean shared region", SnapshotRules.sharedRegion(bundle: "com.microsoft.teams2", window: window, nodes: [node("공유된 화면")]) == shared)
        check("Webex presentation content", SnapshotRules.sharedRegion(bundle: "com.cisco.webex", window: window, nodes: [node("AXImage", "Presentation content")]) == shared)
        check("unrelated app never captured", SnapshotRules.sharedRegion(bundle: "com.apple.Safari", window: window, nodes: [node("Shared content")]) == nil)
        check("share button never captured", SnapshotRules.sharedRegion(bundle: "com.microsoft.teams2", window: window, nodes: [node("AXButton", "Shared content")]) == nil)
        check("screen sharing toolbar never captured", SnapshotRules.sharedRegion(bundle: "com.microsoft.teams2", window: window, nodes: [node("Shared screen toolbar")]) == nil)
        check("Korean share control never captured", SnapshotRules.sharedRegion(bundle: "com.microsoft.teams2", window: window, nodes: [node("공유된 화면 공유 중지")]) == nil)
        check("gallery never captured", SnapshotRules.sharedRegion(bundle: "com.tinyspeck.slackmacgap", window: window, nodes: [node("Shared content participant gallery")]) == nil)
        check("Korean gallery never captured", SnapshotRules.sharedRegion(bundle: "com.tinyspeck.slackmacgap", window: window, nodes: [node("공유된 화면 참가자 갤러리")]) == nil)
        check("generic screen share is insufficient", SnapshotRules.sharedRegion(bundle: "com.microsoft.teams2", window: window, nodes: [node("Screen sharing")]) == nil)
        check("entire meeting window never inferred", SnapshotRules.sharedRegion(bundle: "com.microsoft.teams2", window: window, nodes: [node("Shared content", window)]) == nil)
        check("small shared label never captured", SnapshotRules.sharedRegion(bundle: "com.microsoft.teams2", window: window, nodes: [node("Shared content", CGRect(x: -1180, y: 140, width: 200, height: 50))]) == nil)
        check("offwindow region rejected", SnapshotRules.sharedRegion(bundle: "com.microsoft.teams2", window: window, nodes: [node("Shared content", CGRect(x: -1500, y: 140, width: 800, height: 550))]) == nil)
        let crop = SnapshotRules.pixelCrop(region: shared, window: window, width: 2000, height: 1600)
        check("retina crop negative monitor origin", crop == CGRect(x: 40, y: 200, width: 1600, height: 1100))
        check("offscreen crop rejected", SnapshotRules.pixelCrop(region: CGRect(x: 10, y: 10, width: 20, height: 20), window: window, width: 2000, height: 1600) == nil)
        check("invalid crop rejected", SnapshotRules.pixelCrop(region: shared, window: .zero, width: 2000, height: 1600) == nil)
        let inward = SnapshotRules.pixelCrop(region: CGRect(x: 0.4, y: 0.4, width: 4.1, height: 4.1), window: CGRect(x: 0, y: 0, width: 10, height: 10), width: 10, height: 10)
        check("crop rounds inward", inward == CGRect(x: 1, y: 1, width: 3, height: 3))
        check("paused capture invalid", !SnapshotRules.acceptsCapture(enabled: true, active: false, expected: 4, current: 4))
        check("disabled capture invalid", !SnapshotRules.acceptsCapture(enabled: false, active: true, expected: 4, current: 4))
        check("old generation invalid", !SnapshotRules.acceptsCapture(enabled: true, active: true, expected: 3, current: 4))
        check("live generation accepted", SnapshotRules.acceptsCapture(enabled: true, active: true, expected: 4, current: 4))
        let original = [UInt8](repeating: 40, count: 2560), changed = [UInt8](repeating: 150, count: 2560)
        check("stable first frame accepted", SnapshotRules.shouldSave(previous: nil, previousText: "", next: original, text: "Hello", stableDifference: 0, elapsed: 10))
        check("duplicate suppressed", !SnapshotRules.shouldSave(previous: original, previousText: "Hello", next: original, text: "Hello", stableDifference: 0, elapsed: 10))
        check("video motion suppressed", !SnapshotRules.shouldSave(previous: nil, previousText: "", next: changed, text: "", stableDifference: 0.1, elapsed: 10))
        check("save interval enforced", !SnapshotRules.shouldSave(previous: original, previousText: "Hello", next: changed, text: "New slide", stableDifference: 0, elapsed: 4.9))
        check("changed slide accepted", SnapshotRules.shouldSave(previous: original, previousText: "Hello", next: changed, text: "New slide", stableDifference: 0, elapsed: 6))
        var cursor = original; cursor[100] = 255; cursor[101] = 255
        check("cursor noise suppressed", !SnapshotRules.shouldSave(previous: original, previousText: "Hello", next: cursor, text: "Hello", stableDifference: 0, elapsed: 6))
        check("sparse changed OCR survives identical visual signature", SnapshotRules.shouldSave(previous: original, previousText: "Revenue 100", next: original, text: "Revenue 101", stableDifference: 0, elapsed: 6))
        check("sparse changed text survives one-pixel signature delta", SnapshotRules.shouldSave(previous: original, previousText: "Due 2026", next: cursor, text: "Due 2027", stableDifference: 0, elapsed: 6))
        let complex = String(repeating: "👨‍👩‍👧‍👦", count: 600)
        check("app name bounded by server code points", SnapshotRules.bounded(complex, limit: 128).unicodeScalars.count == 128)
        check("window title bounded by server code points", SnapshotRules.bounded(complex, limit: 512).unicodeScalars.count == 512)
        check("new app process has distinct window identity", SnapshotRules.targetIdentity(windowID: 45, bundle: "com.microsoft.teams2", pid: 90) != SnapshotRules.targetIdentity(windowID: 45, bundle: "com.microsoft.teams2", pid: 91))
        let epoch = Date(timeIntervalSince1970: 1_000)
        var delivery = SnapshotDeliveryState()
        check("first upload staged", delivery.stage(id: "first", revision: 7, fingerprint: original, text: "original", at: epoch))
        check("unacknowledged image not deduplicated", delivery.previous == nil && delivery.previousText.isEmpty)
        check("one pending upload maximum", !delivery.stage(id: "second", revision: 7, fingerprint: changed, text: "changed", at: epoch.addingTimeInterval(6)))
        check("unrelated ack ignored", !delivery.acknowledge(id: "unknown", success: true, revision: 7, at: epoch.addingTimeInterval(1)))
        check("stale generation ack ignored", !delivery.acknowledge(id: "first", success: true, revision: 8, at: epoch.addingTimeInterval(1)))
        check("failed ack accepted without advancing history", delivery.acknowledge(id: "first", success: false, revision: 7, at: epoch.addingTimeInterval(1)) && delivery.previous == nil)
        check("failed upload observes retry delay", !delivery.canAttempt(revision: 7, at: epoch.addingTimeInterval(5)))
        check("failed frame eligible for retry", delivery.stage(id: "retry", revision: 7, fingerprint: original, text: "original", at: epoch.addingTimeInterval(6)))
        check("matching success advances saved history", delivery.acknowledge(id: "retry", success: true, revision: 7, at: epoch.addingTimeInterval(7)) && delivery.previous == original && delivery.previousText == "original")
        check("duplicate acknowledgement ignored", !delivery.acknowledge(id: "retry", success: true, revision: 7, at: epoch.addingTimeInterval(8)))
        check("later frame staged", delivery.stage(id: "timeout", revision: 7, fingerprint: changed, text: "changed", at: epoch.addingTimeInterval(12)))
        check("pending ack survives forty second transport deadline", !delivery.canAttempt(revision: 7, at: epoch.addingTimeInterval(52)) && delivery.pending != nil)
        check("missing ack expires into backoff", !delivery.canAttempt(revision: 7, at: epoch.addingTimeInterval(57)) && delivery.pending == nil && delivery.previous == original)
        check("timed out frame can retry after bounded delay", delivery.canAttempt(revision: 7, at: epoch.addingTimeInterval(62)))
        var retrying = SnapshotDeliveryState(), retryClock = epoch
        var boundedRetries = true
        for (index, delay) in [5.0, 10, 20, 40, 60, 60].enumerated() {
            boundedRetries = boundedRetries && retrying.stage(id: "failure-\(index)", revision: 7, fingerprint: original, text: "slide", at: retryClock)
            boundedRetries = boundedRetries && retrying.acknowledge(id: "failure-\(index)", success: false, revision: 7, at: retryClock)
            boundedRetries = boundedRetries && !retrying.canAttempt(revision: 7, at: retryClock.addingTimeInterval(delay - 0.1))
            retryClock = retryClock.addingTimeInterval(delay)
            boundedRetries = boundedRetries && retrying.canAttempt(revision: 7, at: retryClock)
        }
        check("consecutive failures back off to bounded sixty seconds", boundedRetries)
        var bothHistory = SnapshotHistories()
        bothHistory.useTarget("meeting-window", lane: .incoming)
        bothHistory.useTarget("my-presentation", lane: .selected)
        check("both incoming upload staged", bothHistory[.incoming].delivery.stage(id: "incoming-upload", revision: 12, fingerprint: original, text: "remote slide", at: epoch))
        check("both own upload staged independently", bothHistory[.selected].delivery.stage(id: "own-upload", revision: 12, fingerprint: changed, text: "my slide", at: epoch))
        check("both histories bound pending uploads to two", !bothHistory[.incoming].delivery.stage(id: "extra-incoming", revision: 12, fingerprint: changed, text: "extra", at: epoch.addingTimeInterval(6)) && !bothHistory[.selected].delivery.stage(id: "extra-own", revision: 12, fingerprint: original, text: "extra", at: epoch.addingTimeInterval(6)))
        check("incoming ack routes without clearing own pending", bothHistory.acknowledge(id: "incoming-upload", success: true, revision: 12, at: epoch.addingTimeInterval(1)) && bothHistory[.incoming].delivery.previousText == "remote slide" && bothHistory[.selected].delivery.pending?.id == "own-upload")
        check("both rejects stale-generation own ack", !bothHistory.acknowledge(id: "own-upload", success: true, revision: 13, at: epoch.addingTimeInterval(1)))
        check("own ack routes without overwriting incoming history", bothHistory.acknowledge(id: "own-upload", success: true, revision: 12, at: epoch.addingTimeInterval(2)) && bothHistory[.selected].delivery.previousText == "my slide" && bothHistory[.incoming].delivery.previousText == "remote slide")
        for _ in 0..<3 {
            bothHistory.useTarget("meeting-window", lane: .incoming)
            bothHistory.useTarget("my-presentation", lane: .selected)
        }
        check("alternating targets preserves both dedup histories", bothHistory[.incoming].delivery.previous == original && bothHistory[.selected].delivery.previous == changed)
        check("returning incoming unchanged slide stays deduplicated", !SnapshotRules.shouldSave(previous: bothHistory[.incoming].delivery.previous, previousText: bothHistory[.incoming].delivery.previousText, next: original, text: "remote slide", stableDifference: 0, elapsed: 10))
        check("returning own unchanged slide stays deduplicated", !SnapshotRules.shouldSave(previous: bothHistory[.selected].delivery.previous, previousText: bothHistory[.selected].delivery.previousText, next: changed, text: "my slide", stableDifference: 0, elapsed: 10))
        bothHistory.useTarget("new-own-window", lane: .selected)
        check("new own target resets only own history", bothHistory[.selected].delivery.previous == nil && bothHistory[.incoming].delivery.previous == original)
        bothHistory.clear(.selected)
        check("missing own target preserves incoming history", bothHistory[.incoming].delivery.previous == original)
        bothHistory.useTarget("new-meeting-window", lane: .incoming)
        check("new incoming target starts with empty lane history", bothHistory[.incoming].delivery.previous == nil)
        for action in ["picker completion", "picker cancellation"] {
            var pickerHistory = SnapshotHistories()
            pickerHistory.useTarget("remote", lane: .incoming)
            pickerHistory.useTarget("old-own", lane: .selected)
            _ = pickerHistory[.incoming].delivery.stage(id: "remote-in-flight", revision: 20, fingerprint: original, text: "remote slide", at: epoch)
            _ = pickerHistory[.selected].delivery.stage(id: "old-own-in-flight", revision: 20, fingerprint: changed, text: "old own slide", at: epoch)
            pickerHistory.selectionChanged(mode: 2, from: 20, to: 21)
            check("\(action) preserves incoming pending identity", pickerHistory[.incoming].delivery.pending?.id == "remote-in-flight" && pickerHistory[.incoming].delivery.pending?.revision == 21)
            check("\(action) cancels old selected pending", pickerHistory[.selected].delivery.pending == nil && !pickerHistory.acknowledge(id: "old-own-in-flight", success: true, revision: 21, at: epoch.addingTimeInterval(1)))
            check("\(action) accepts incoming ack at new generation", pickerHistory.acknowledge(id: "remote-in-flight", success: true, revision: 21, at: epoch.addingTimeInterval(1)))
            check("\(action) avoids duplicate incoming frame", !SnapshotRules.shouldSave(previous: pickerHistory[.incoming].delivery.previous, previousText: pickerHistory[.incoming].delivery.previousText, next: original, text: "remote slide", stableDifference: 0, elapsed: 6))
            _ = pickerHistory[.incoming].delivery.stage(id: "pre-privacy-boundary", revision: 21, fingerprint: changed, text: "new remote slide", at: epoch.addingTimeInterval(7))
            // Pause/off replaces the entire bank, unlike a selected-lane change.
            pickerHistory = SnapshotHistories()
            pickerHistory.selectionChanged(mode: 2, from: 22, to: 23)
            check("\(action) cannot revive ack after pause or off", !pickerHistory.acknowledge(id: "pre-privacy-boundary", success: true, revision: 23, at: epoch.addingTimeInterval(8)))
        }
        var stalePending = SnapshotDeliveryState()
        _ = stalePending.stage(id: "old-context", revision: 30, fingerprint: original, text: "slide", at: epoch)
        stalePending.rebasePending(from: 31, to: 32)
        check("picker rebase never revives unrelated stale generation", !stalePending.acknowledge(id: "old-context", success: true, revision: 32, at: epoch.addingTimeInterval(1)))
        check("OCR whitespace ignored", SnapshotRules.normalizedText("Hello world") == SnapshotRules.normalizedText("hello\nworld"))
        check("negative sign is meaningful OCR change", SnapshotRules.normalizedText("Margin -5%") != SnapshotRules.normalizedText("Margin 5%"))
        check("decimal punctuation is meaningful OCR change", SnapshotRules.normalizedText("Cost 0.19") != SnapshotRules.normalizedText("Cost 019"))
        check("different OCR detected", SnapshotRules.normalizedText("Quarterly revenue") != SnapshotRules.normalizedText("New integration plan"))
        // Synthetic slide only: no desktop capture, AX enumeration or TCC requests.
        guard let context = CGContext(data: nil, width: 1000, height: 600, bitsPerComponent: 8, bytesPerRow: 4000, space: CGColorSpaceCreateDeviceRGB(), bitmapInfo: CGImageAlphaInfo.noneSkipLast.rawValue) else { fatalError("image context") }
        context.setFillColor(CGColor(gray: 1, alpha: 1)); context.fill(CGRect(x: 0, y: 0, width: 1000, height: 600))
        let font = CTFontCreateWithName("Helvetica-Bold" as CFString, 54, nil)
        let attributes: [NSAttributedString.Key: Any] = [NSAttributedString.Key(kCTFontAttributeName as String): font, NSAttributedString.Key(kCTForegroundColorAttributeName as String): CGColor(gray: 0, alpha: 1)]
        let line = CTLineCreateWithAttributedString(NSAttributedString(string: "YEOUL SLIDE 2026", attributes: attributes))
        context.textPosition = CGPoint(x: 50, y: 300); CTLineDraw(line, context)
        let image = context.makeImage()!
        let text = try SnapshotImages.ocr(image)
        check("Vision reads synthetic slide", text.uppercased().contains("YEOUL") && text.contains("2026"))
        let jpeg = SnapshotImages.jpeg(image, limit: 512 * 1024)
        check("full JPEG bounded", jpeg != nil && jpeg!.count <= 512 * 1024)
        let thumbnail = SnapshotImages.resize(image, longest: 360)!
        check("thumbnail dimensions bounded", max(thumbnail.width, thumbnail.height) == 360)
        check("thumbnail JPEG bounded", SnapshotImages.jpeg(thumbnail, limit: 96 * 1024)!.count <= 96 * 1024)
        check("grayscale signature bounded", SnapshotImages.grayscale(image).count == 2560)
        let imageDetail = SnapshotImages.visualDetail(image)
        check("detail image stays bounded", imageDetail.pixels.count <= 960 * 960)
        check("identical pixels with unstable OCR are not a new slide", !SnapshotRules.shouldSave(previous: SnapshotImages.grayscale(image), previousText: "Cost $0.19", next: SnapshotImages.grayscale(image), text: "Cost 50.19", stableDifference: 0, elapsed: 6, textVisualChanged: imageDetail.changed(from: imageDetail)))
        let compressionNoise = SnapshotVisualDetail(width: 64, height: 40, pixels: original.map { $0 + 24 })
        let originalDetail = SnapshotVisualDetail(width: 64, height: 40, pixels: original)
        check("observed Teams codec noise cannot authorize an OCR-only save", !compressionNoise.changed(from: originalDetail))
        func numberImage(_ number: String) -> CGImage {
            let c = CGContext(data: nil, width: 1000, height: 600, bitsPerComponent: 8, bytesPerRow: 4000, space: CGColorSpaceCreateDeviceRGB(), bitmapInfo: CGImageAlphaInfo.noneSkipLast.rawValue)!
            c.setFillColor(CGColor(gray: 1, alpha: 1)); c.fill(CGRect(x: 0, y: 0, width: 1000, height: 600))
            let line = CTLineCreateWithAttributedString(NSAttributedString(string: "Revenue " + number, attributes: attributes))
            c.textPosition = CGPoint(x: 50, y: 300); CTLineDraw(line, c)
            return c.makeImage()!
        }
        let n100 = numberImage("100"), n101 = numberImage("101")
        let d100 = SnapshotImages.visualDetail(n100), d101 = SnapshotImages.visualDetail(n101)
        check("real single-digit image edit remains detectable", d101.changed(from: d100))
        check("single-digit edit survives the actual save gate", SnapshotRules.shouldSave(previous: SnapshotImages.grayscale(n100), previousText: "Revenue 100", next: SnapshotImages.grayscale(n101), text: "Revenue 101", stableDifference: 0, elapsed: 6, textVisualChanged: d101.changed(from: d100)))
        check("return to previous number is not suppressed as historical OCR", d100.changed(from: d101))
        var detailDelivery = SnapshotDeliveryState()
        check("detail pending is staged", detailDelivery.stage(id: "detail", revision: 9, fingerprint: original, text: "Revenue 100", at: epoch, detail: d100))
        check("unacknowledged detail never advances baseline", detailDelivery.previousDetail == nil)
        check("correct ACK commits detail baseline", detailDelivery.acknowledge(id: "detail", success: true, revision: 9, at: epoch.addingTimeInterval(1)) && !d100.changed(from: detailDelivery.previousDetail))

        enum SyntheticOCRError: Error { case unavailable }
        let failedOCR = SnapshotImages.readText(image, recognize: { _ in throw SyntheticOCRError.unavailable })
        check("OCR exception becomes empty text with warning", failedOCR.failed && failedOCR.text.isEmpty)
        check("OCR failure keeps first valid image eligible", SnapshotRules.shouldSave(previous: nil, previousText: "", next: SnapshotImages.grayscale(image), text: failedOCR.text, stableDifference: 0, elapsed: 6) && SnapshotImages.jpeg(image, limit: 512 * 1024) != nil)
        // Exercise the same crop adapter used by capture, with outside text and
        // a red outside border. Only the white center may reach encoded pixels.
        context.setFillColor(CGColor(red: 1, green: 0, blue: 0, alpha: 1)); context.fill(CGRect(x: 0, y: 0, width: 1000, height: 600))
        context.setFillColor(CGColor(gray: 1, alpha: 1)); context.fill(CGRect(x: 100, y: 150, width: 800, height: 300))
        func draw(_ value: String, at position: CGPoint) {
            let line = CTLineCreateWithAttributedString(NSAttributedString(string: value, attributes: attributes))
            context.textPosition = position; CTLineDraw(line, context)
        }
        draw("OUTSIDE PRIVATE 9999", at: CGPoint(x: 45, y: 520))
        draw("INSIDE YEOUL 2026", at: CGPoint(x: 140, y: 290))
        draw("OUTSIDE SECRET 8888", at: CGPoint(x: 45, y: 40))
        let syntheticWindow = context.makeImage()!
        let fullText = try SnapshotImages.ocr(syntheticWindow).uppercased()
        check("synthetic fixture includes outside text", fullText.contains("OUTSIDE") && fullText.contains("INSIDE"))
        let safe = SnapshotImages.sharedContent(syntheticWindow, region: CGRect(x: 100, y: 150, width: 800, height: 300), window: CGRect(x: 0, y: 0, width: 1000, height: 600))!
        let movedSafe = SnapshotImages.sharedContent(syntheticWindow, region: CGRect(x: -1100, y: 190, width: 800, height: 300), window: CGRect(x: -1200, y: 40, width: 1000, height: 600))!
        check("moved window retains identical cropped content", SnapshotImages.grayscale(movedSafe) == SnapshotImages.grayscale(safe))
        check("production crop returns only shared area", safe.width == 800 && safe.height == 300)
        let safeJPEG = SnapshotImages.jpeg(safe, limit: 512 * 1024)!
        let decodedSource = CGImageSourceCreateWithData(safeJPEG as CFData, nil)!
        let decoded = CGImageSourceCreateImageAtIndex(decodedSource, 0, nil)!
        let encodedText = try SnapshotImages.ocr(decoded).uppercased()
        check("encoded cropped OCR includes inside text", encodedText.contains("INSIDE") && encodedText.contains("2026"))
        check("encoded cropped OCR excludes outside text", !encodedText.contains("OUTSIDE") && !encodedText.contains("PRIVATE") && !encodedText.contains("SECRET") && !encodedText.contains("9999") && !encodedText.contains("8888"))
        let gray = SnapshotImages.grayscale(decoded)
        check("encoded crop excludes red outside pixels", [gray[0], gray[63], gray[39 * 64], gray[40 * 64 - 1]].allSatisfy { $0 > 245 })
        print("\(count) snapshot tests passed (synthetic images only; no TCC or hardware capture).")
    }
}
