// Concatenated after production AudioCapture.swift by scripts/test-native.py so
// tests exercise the private production converter without requesting OS access.
private let testLock = NSLock()
private var testPackets = [[UInt8]]()
private var testStatuses = [String]()
private var testEvents = [String]()
private let testCallback: AudioCallback = { _, data, length, _, status in
    testLock.lock(); defer { testLock.unlock() }
    if let data, length > 0 {
        testPackets.append(Array(UnsafeBufferPointer(start: data, count: Int(length))))
        testEvents.append("packet")
    }
    if let status {
        let text = String(cString: status)
        testStatuses.append(text)
        testEvents.append(text)
    }
}
private func fixture(rate: Double, frames: Int, channels: AVAudioChannelCount = 2, interleaved: Bool = false) -> AVAudioPCMBuffer {
    let format = AVAudioFormat(commonFormat: .pcmFormatFloat32, sampleRate: rate, channels: channels, interleaved: interleaved)!
    let buffer = AVAudioPCMBuffer(pcmFormat: format, frameCapacity: AVAudioFrameCount(frames))!
    buffer.frameLength = AVAudioFrameCount(frames)
    for channel in 0..<Int(channels) {
        for frame in 0..<frames {
            let sample = Float(sin(Double(frame) * 2 * .pi * 1000 / rate) * 0.3)
            if interleaved { buffer.floatChannelData![0][frame * Int(channels) + channel] = sample }
            else { buffer.floatChannelData![channel][frame] = sample }
        }
    }
    return buffer
}
private func resetResults() { testLock.lock(); testPackets = []; testStatuses = []; testEvents = []; testLock.unlock() }
private func check(_ condition: @autoclosure () -> Bool, _ message: String) {
    if !condition() { fatalError(message) }
}
@main private struct PCMTests {
    static func main() async {
        var passed = [String]()
        for rate in [48_000.0, 44_100.0, 16_000.0] {
            resetResults()
            let owner = AudioCapture(mic: true, system: false, callback: testCallback)
            let processor = PCMProcessor(source: 0, owner: owner)
            withExtendedLifetime(owner) {
                processor.enqueue(fixture(rate: rate, frames: Int(rate)))
                processor.queue.sync {}
                check(testStatuses.isEmpty, "Unexpected converter error: \(testStatuses)")
                check((9...10).contains(testPackets.count), "Incorrect duration at \(rate): \(testPackets.count) packets")
                check(testPackets.allSatisfy { $0.count == 3200 }, "Incorrect packet size")
                let bytes = testPackets.flatMap { $0 }
                let samples = stride(from: 0, to: bytes.count, by: 2).map { Int16(bitPattern: UInt16(bytes[$0]) | UInt16(bytes[$0+1]) << 8) }
                let rms = sqrt(samples.reduce(0.0) { $0 + pow(Double($1) / 32768, 2) } / Double(samples.count))
                let crossings = zip(samples, samples.dropFirst()).filter { ($0 < 0) != ($1 < 0) }.count
                check((0.15...0.30).contains(rms), "Incorrect downmix amplitude: \(rms)")
                check((1700...2100).contains(crossings), "Incorrect resample frequency: \(crossings)")
            }
            passed.append("\(Int(rate))Hz stereo Float32 -> 16k mono PCM16, 100ms packets")
        }
        // Real capture produces short buffers. Queue barriers model real pacing
        // without letting an artificial producer intentionally overflow the mailbox.
        for rate in [48_000.0, 44_100.0, 16_000.0] {
            for milliseconds in [20, 100] {
                for interleaved in [false, true] {
                    resetResults()
                    let owner = AudioCapture(mic: true, system: false, callback: testCallback)
                    let processor = PCMProcessor(source: 0, owner: owner)
                    for _ in 0..<(2000 / milliseconds) {
                        processor.enqueue(fixture(rate: rate, frames: Int(rate) * milliseconds / 1000, interleaved: interleaved))
                        processor.queue.sync {}
                    }
                    check(testStatuses.isEmpty, "Paced converter errors: \(testStatuses)")
                    owner.deactivate()
                    await processor.drainForStop()
                    let gaps = testStatuses.filter { $0.hasPrefix("audio.gap:") }.reduce(0) { $0 + Int($1.split(separator: ":").last!)! }
                    let accounted = testPackets.reduce(0) { $0 + $1.count / 2 } + gaps
                    check(accounted == 32_000, "Paced conversion silently lost samples at \(rate), \(milliseconds)ms, interleaved=\(interleaved): \(accounted)/32000")
                    check(testPackets.count >= 19, "Paced capture produced too few packets")
                    passed.append("\(Int(rate))Hz stereo \(interleaved ? "interleaved" : "planar") \(milliseconds)ms chunks: 2s fully accounted")
                }
            }
        }
        resetResults()
        let owner = AudioCapture(mic: true, system: false, callback: testCallback)
        let processor = PCMProcessor(source: 0, owner: owner)
        processor.queue.suspend()
        for _ in 0..<6 { processor.enqueue(fixture(rate: 16_000, frames: 1600, channels: 1)) }
        processor.queue.resume()
        processor.queue.sync {}
        check(testPackets.count == 4, "Bounded queue accepted more than four buffers")
        check(testEvents == Array(repeating: "packet", count: 4), "Later overflow must not precede older queued audio: \(testEvents)")
        processor.enqueue(fixture(rate: 16_000, frames: 1600, channels: 1))
        processor.queue.sync {}
        check(testEvents == Array(repeating: "packet", count: 4) + ["audio.gap:3200", "packet"], "Overflow gap must follow buffered older audio and precede the next accepted buffer: \(testEvents)")
        passed.append("Bounded queue overflow -> exact gap in chronological order")
        resetResults()
        processor.queue.suspend()
        for _ in 0..<2 { processor.enqueue(fixture(rate: 16_000, frames: 1600, channels: 1)) }
        processor.reset()
        processor.enqueue(fixture(rate: 16_000, frames: 1600, channels: 1))
        processor.queue.resume()
        processor.queue.sync {}
        check(testEvents == ["audio.gap:3200", "packet"], "Reset must reject queued old generation and account losses before new PCM: \(testEvents)")
        passed.append("Generation reset rejects stale queued audio and preserves loss accounting")
        resetResults()
        processor.queue.suspend()
        for _ in 0..<6 { processor.enqueue(fixture(rate: 16_000, frames: 1600, channels: 1)) }
        processor.queue.resume()
        processor.queue.sync {}
        await processor.drainForStop()
        check(testEvents == Array(repeating: "packet", count: 4) + ["audio.gap:3200"], "Stop must report trailing overflow after older audio: \(testEvents)")
        passed.append("Stop drains trailing overflow after older queued PCM")
        resetResults()
        processor.enqueue(fixture(rate: 16_000, frames: 800, channels: 1))
        processor.queue.sync {}
        processor.reset()
        processor.queue.sync {}
        check(testPackets.isEmpty, "Sub-packet PCM must wait")
        check(testStatuses.contains("audio.gap:800"), "Reset must report discarded remainder")
        passed.append("Reset drops old remainder with explicit gap")
        resetResults()
        processor.enqueue(fixture(rate: 16_000, frames: 800, channels: 1))
        processor.queue.sync {}
        owner.deactivate()
        await processor.drainForStop()
        check(testStatuses.contains("audio.gap:800"), "Stop must report remainder after deactivation")
        passed.append("Stop drains remainder after capture gate closes")

        for failure in ["copy", "format", "output", "slice", "conversion"] {
            resetResults()
            let failureOwner = AudioCapture(mic: true, system: false, callback: testCallback)
            var failing = false
            let failureProcessor = PCMProcessor(source: 0, owner: failureOwner, failAt: { point in failing && point == failure })
            failureProcessor.enqueue(fixture(rate: 16_000, frames: 800, channels: 1))
            failureProcessor.queue.sync {}
            failing = true
            let changedRate = failure == "format" ? 48_000.0 : 16_000.0
            failureProcessor.enqueue(fixture(rate: changedRate, frames: Int(changedRate / 10), channels: 1))
            failureProcessor.queue.sync {}
            check(testPackets.isEmpty, "Failure must not publish old partial PCM: \(failure)")
            let loss = testStatuses.filter { $0.hasPrefix("audio.gap:") }.reduce(0) { $0 + Int($1.split(separator: ":").last!)! }
            check(loss == 2400, "Failure must account prior 800 remainder plus failed 1600 input: \(failure), \(testStatuses)")
            check(testStatuses.contains { $0.hasPrefix("error:") }, "Failure must report an actionable source error")
            failing = false
            failureProcessor.enqueue(fixture(rate: 16_000, frames: 1600, channels: 1))
            failureProcessor.queue.sync {}
            check(testPackets.count == 1, "Converter must recover without retaining pre-failure remainder")
            check(testEvents.last == "packet", "All earlier loss notices must precede recovered PCM")
            passed.append("\(failure) failure: exact 2400-sample loss, reset, chronological recovery")
        }
        resetResults()
        let fractionalOwner = AudioCapture(mic: true, system: false, callback: testCallback)
        let fractional = PCMProcessor(source: 0, owner: fractionalOwner, failAt: { $0 == "output" })
        for _ in 0..<60 {
            fractional.enqueue(fixture(rate: 44_100, frames: 49, channels: 1))
            fractional.queue.sync {}
        }
        let fractionalLoss = testStatuses.filter { $0.hasPrefix("audio.gap:") }.reduce(0) { $0 + Int($1.split(separator: ":").last!)! }
        check(fractionalLoss == Int(floor(60.0 * 49 * 16_000 / 44_100)), "Loss clock must accumulate fractional resampling frames without per-buffer rounding drift")
        passed.append("44.1kHz failed short buffers preserve exact fractional output clock")
        resetResults()
        let rejectedOwner = AudioCapture(mic: true, system: false, callback: testCallback)
        let rejected = PCMProcessor(source: 0, owner: rejectedOwner)
        rejected.enqueue(fixture(rate: 16_000, frames: 800, channels: 1))
        rejected.queue.sync {}
        rejected.reject(frames: 882, rate: 44_100, error: "error:test_system_buffer")
        rejected.queue.sync {}
        check(testStatuses.first == "audio.gap:1120", "Pre-PCM format/allocation failures must clear and account earlier partial PCM")
        rejected.enqueue(fixture(rate: 16_000, frames: 1600, channels: 1))
        rejected.queue.sync {}
        check(testEvents.last == "packet", "Rejected system buffer loss must precede the next PCM")
        passed.append("Pre-PCM system buffer rejection accounts loss and clears partial converter state")

        resetResults()
        let generationOwner = AudioCapture(mic: true, system: false, callback: testCallback)
        let generationProcessor = PCMProcessor(source: 0, owner: generationOwner)
        let removedTap = generationProcessor.captureGeneration()
        generationProcessor.reset()
        generationProcessor.queue.sync {}
        generationProcessor.enqueue(fixture(rate: 16_000, frames: 1600, channels: 1), expectedGeneration: removedTap)
        generationProcessor.queue.sync {}
        check(testEvents.isEmpty, "A late callback from a removed hardware tap must not enter a new capture generation")
        generationProcessor.enqueue(fixture(rate: 16_000, frames: 1600, channels: 1), expectedGeneration: generationProcessor.captureGeneration())
        generationProcessor.queue.sync {}
        check(testEvents == ["packet"], "Current capture generation must remain usable")
        passed.append("Removed hardware callback generation cannot replay into restarted input")
        check(audio_is_stopped() == 1, "Initial native state must be stopped")
        _ = owner
        print("NATIVE_PCM_TESTS " + String(data: try! JSONSerialization.data(withJSONObject: ["passed": passed, "count": passed.count], options: [.sortedKeys]), encoding: .utf8)!)
    }
}
