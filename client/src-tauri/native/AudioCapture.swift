import AVFoundation
import CoreMedia
import CoreAudio
import Foundation
import ScreenCaptureKit

public typealias AudioCallback = @convention(c) (
    Int32, UnsafePointer<UInt8>?, Int32, Float, UnsafePointer<CChar>?
) -> Void

// The callback must copy its arguments and return promptly. It runs on capture queues,
// never on the webview thread. No audio is written to disk.
private final class PCMProcessor: @unchecked Sendable {
    let source: Int32
    let queue: DispatchQueue
    private let capacity = DispatchSemaphore(value: 4)
    private let gapLock = NSLock()
    private var lostFrames = 0
    private var clockFraction = 0.0
    private var generation = 0
    private var converter: AVAudioConverter?
    private var inputFormat: AVAudioFormat?
    private var pending = Data()
    // Accepted logical output-clock samples which have not been published. This
    // includes converter latency as well as the visible sub-packet remainder.
    private var bufferedSamples = 0
    private let outputFormat = AVAudioFormat(commonFormat: .pcmFormatInt16, sampleRate: 16_000, channels: 1, interleaved: false)!
    private weak var owner: AudioCapture?
    private let failAt: ((String) -> Bool)?

    init(source: Int32, owner: AudioCapture, failAt: ((String) -> Bool)? = nil) {
        self.source = source
        self.owner = owner
        self.failAt = failAt
        queue = DispatchQueue(label: "dev.local.captions.pcm.\(source)", qos: .userInitiated)
    }

    private func outputFrames(_ frames: Int, rate: Double) -> Int {
        guard rate.isFinite, rate > 0 else { return 0 }
        gapLock.lock(); defer { gapLock.unlock() }
        let exact = Double(frames) * 16_000 / rate + clockFraction
        let count = Int(floor(exact + 1e-9))
        clockFraction = exact - Double(count)
        return count
    }

    func captureGeneration() -> Int { gapLock.lock(); defer { gapLock.unlock() }; return generation }
    func enqueue(_ input: AVAudioPCMBuffer, expectedGeneration: Int? = nil) {
        guard let owner, owner.isEnabled(source) else { return }
        gapLock.lock()
        let capturedGeneration = expectedGeneration ?? generation
        let current = capturedGeneration == generation
        gapLock.unlock()
        guard current else { return } // callback from a removed hardware tap/stream
        let inputFrames = outputFrames(Int(input.frameLength), rate: input.format.sampleRate)
        guard capacity.wait(timeout: .now()) == .success else { noteGap(inputFrames); return }
        let precedingGap = takeGap()
        let copied = failAt?("copy") == true ? nil : AVAudioPCMBuffer(pcmFormat: input.format, frameCapacity: input.frameLength)
        var validCopy = copied != nil
        if let copied {
            copied.frameLength = input.frameLength
            let src = UnsafeMutableAudioBufferListPointer(input.mutableAudioBufferList)
            let dst = UnsafeMutableAudioBufferListPointer(copied.mutableAudioBufferList)
            validCopy = src.count == dst.count
            for index in 0..<min(src.count, dst.count) {
                guard let from = src[index].mData, let to = dst[index].mData else { validCopy = false; continue }
                memcpy(to, from, Int(src[index].mDataByteSize))
            }
        }
        let completeCopy = validCopy
        queue.async { [self] in
            defer { capacity.signal() }
            gapLock.lock(); let current = generation == capturedGeneration; gapLock.unlock()
            guard owner.isEnabled(source), current else { noteGap(precedingGap + inputFrames); return }
            if completeCopy, let copied { process(copied, inputFrames: inputFrames, precedingGap: precedingGap) }
            else {
                // Run failure accounting behind older accepted buffers, before any
                // newer PCM. Allocation failure must not move a gap into the past.
                discard(extra: precedingGap + inputFrames, error: "error:audio_input_allocation")
            }
        }
    }

    // ScreenCaptureKit can reject a buffer before a PCM buffer is constructed.
    // Keep that loss on this source's same serial output timeline.
    func reject(frames: Int, rate: Double, error: String) {
        let count = outputFrames(frames, rate: rate)
        guard capacity.wait(timeout: .now()) == .success else { noteGap(count); return }
        let precedingGap = takeGap()
        queue.async { [self] in defer { capacity.signal() }; discard(extra: precedingGap + count, error: error) }
    }

    func reset() {
        gapLock.lock(); generation += 1; gapLock.unlock()
        queue.async { [self] in discard(extra: takeGap()) }
    }
    func drainForStop() async {
        await withCheckedContinuation { continuation in
            queue.async { [self] in discard(extra: takeGap()); continuation.resume() }
        }
    }
    private func noteGap(_ frames: Int) { gapLock.lock(); lostFrames += frames; gapLock.unlock() }
    private func takeGap() -> Int { gapLock.lock(); defer { gapLock.unlock() }; let n = lostFrames; lostFrames = 0; return n }
    private func discard(extra: Int = 0, error: String? = nil) {
        let lost = max(0, bufferedSamples) + extra
        bufferedSamples = 0
        pending.removeAll(keepingCapacity: true)
        converter?.reset(); converter = nil; inputFormat = nil
        if lost > 0 { owner?.status(source, "audio.gap:\(lost)", allowInactive: true) }
        if let error { owner?.status(source, error, allowInactive: true) }
    }

    private func process(_ input: AVAudioPCMBuffer, inputFrames: Int, precedingGap: Int) {
        guard let owner else { return }
        if precedingGap > 0 { discard(extra: precedingGap) }
        if inputFormat != input.format {
            if inputFormat != nil { discard() }
            inputFormat = input.format
            converter = failAt?("format") == true ? nil : AVAudioConverter(from: input.format, to: outputFormat)
            converter?.primeMethod = .none
            converter?.downmix = true
        }
        bufferedSamples += inputFrames
        guard let converter else { discard(error: "error:unsupported_audio_format"); return }
        let frames = AVAudioFrameCount(ceil(Double(input.frameLength) * 16_000 / input.format.sampleRate)) + 64
        guard failAt?("output") != true, let converted = AVAudioPCMBuffer(pcmFormat: outputFormat, frameCapacity: frames) else {
            discard(error: "error:audio_output_allocation"); return
        }
        var inputOffset: AVAudioFrameCount = 0
        var allocationFailed = false
        var error: NSError?
        let result = converter.convert(to: converted, error: &error) { requested, state in
            guard inputOffset < input.frameLength else { state.pointee = .noDataNow; return nil }
            let count = min(requested, input.frameLength - inputOffset)
            guard self.failAt?("slice") != true, let slice = AVAudioPCMBuffer(pcmFormat: input.format, frameCapacity: count) else {
                allocationFailed = true; state.pointee = .noDataNow; return nil
            }
            slice.frameLength = count
            let src = UnsafeMutableAudioBufferListPointer(input.mutableAudioBufferList)
            let dst = UnsafeMutableAudioBufferListPointer(slice.mutableAudioBufferList)
            for channel in 0..<min(src.count, dst.count) {
                let bytesPerFrame = Int(src[channel].mDataByteSize) / Int(input.frameLength)
                guard let from = src[channel].mData, let to = dst[channel].mData else {
                    allocationFailed = true; state.pointee = .noDataNow; return nil
                }
                memcpy(to, from.advanced(by: Int(inputOffset) * bytesPerFrame), Int(count) * bytesPerFrame)
            }
            inputOffset += count
            state.pointee = .haveData
            return slice
        }
        guard !allocationFailed, failAt?("conversion") != true, result != .error, error == nil,
              let samples = converted.int16ChannelData?[0] else {
            discard(error: "error:audio_conversion:\(error?.localizedDescription ?? "buffer_or_format_failure")"); return
        }
        pending.append(UnsafeRawPointer(samples).assumingMemoryBound(to: UInt8.self), count: Int(converted.frameLength) * 2)
        while pending.count >= 3_200 {
            if owner.packet(source, pending.prefix(3_200)) { bufferedSamples -= 1_600 }
            else { noteGap(1_600); bufferedSamples -= 1_600 }
            pending.removeFirst(3_200)
        }
    }
}

private final class AudioCapture: NSObject, SCStreamOutput, SCStreamDelegate, @unchecked Sendable {
    private let lock = NSLock()
    private var active = true
    private var micEnabled: Bool
    private var systemEnabled: Bool
    private var systemStreamIdentity: ObjectIdentifier?
    private var systemPCMGeneration = 0
    private var systemRequest = 0
    private let callback: AudioCallback
    // Hardware and SCStream lifecycle are confined to the main actor. PCM processing
    // is independently serialized for each source.
    @MainActor private var engine: AVAudioEngine?
    @MainActor private var stream: SCStream?
    @MainActor private var micTapInstalled = false
    @MainActor private var routeObserver: NSObjectProtocol?
    @MainActor private var microphoneGeneration = 0
    @MainActor private var systemGeneration = 0
    @MainActor private var systemTask: Task<Void, Never>?
    @MainActor private var inputDeviceListener: AudioObjectPropertyListenerBlock?
    @MainActor private var outputDeviceListener: AudioObjectPropertyListenerBlock?
    private var micPCM: PCMProcessor!
    private var systemPCM: PCMProcessor!

    init(mic: Bool, system: Bool, callback: @escaping AudioCallback) {
        self.micEnabled = mic
        self.systemEnabled = system
        self.callback = callback
        super.init()
        micPCM = PCMProcessor(source: 0, owner: self)
        systemPCM = PCMProcessor(source: 1, owner: self)
    }

    func isEnabled(_ source: Int32) -> Bool {
        lock.lock()
        defer { lock.unlock() }
        return active && (source == 0 ? micEnabled : systemEnabled)
    }

    func status(_ source: Int32, _ message: String, allowInactive: Bool = false) {
        lock.lock()
        defer { lock.unlock() }
        guard allowInactive || (active && (source == 0 ? micEnabled : systemEnabled)) else { return }
        message.withCString { callback(source, nil, 0, 0, $0) }
    }

    func packet(_ source: Int32, _ data: Data.SubSequence) -> Bool {
        lock.lock()
        defer { lock.unlock() }
        guard active && (source == 0 ? micEnabled : systemEnabled) else { return false }
        data.withUnsafeBytes { raw in
            guard let bytes = raw.bindMemory(to: UInt8.self).baseAddress else { return }
            var sum: Double = 0
            for offset in stride(from: 0, to: raw.count, by: 2) {
                let sample = Int16(bitPattern: UInt16(bytes[offset]) | UInt16(bytes[offset + 1]) << 8)
                let value = Double(sample) / 32_768
                sum += value * value
            }
            callback(source, bytes, Int32(raw.count), Float(sqrt(sum / Double(raw.count / 2))), nil)
        }
        return true
    }

    @MainActor func start() {
        guard isEnabled(0) || isEnabled(1) else { return }
        observeInputAvailability()
        observeOutputAvailability()
        if isEnabled(0) { Task { await startMicrophone() } }
        if isEnabled(1) { systemTask = Task { await startSystem() } }
    }

    private static var inputAddress: AudioObjectPropertyAddress { AudioObjectPropertyAddress(mSelector: kAudioHardwarePropertyDefaultInputDevice, mScope: kAudioObjectPropertyScopeGlobal, mElement: kAudioObjectPropertyElementMain) }
    private static var outputAddress: AudioObjectPropertyAddress { AudioObjectPropertyAddress(mSelector: kAudioHardwarePropertyDefaultOutputDevice, mScope: kAudioObjectPropertyScopeGlobal, mElement: kAudioObjectPropertyElementMain) }
    @MainActor private func observeInputAvailability() {
        guard inputDeviceListener == nil else { return }
        let listener: AudioObjectPropertyListenerBlock = { [weak self] _, _ in
            Task { @MainActor in
                guard let self, self.isEnabled(0) else { return }
                self.status(0, "device.changed:microphone")
                self.stopMicrophone()
                await self.startMicrophone()
            }
        }
        var address = Self.inputAddress
        let result = AudioObjectAddPropertyListenerBlock(AudioObjectID(kAudioObjectSystemObject), &address, .main, listener)
        if result == noErr { inputDeviceListener = listener }
        else { status(0, "error:microphone_device_observer:\(result)") }
    }
    @MainActor private func stopObservingInputAvailability() {
        guard let listener = inputDeviceListener else { return }
        var address = Self.inputAddress
        AudioObjectRemovePropertyListenerBlock(AudioObjectID(kAudioObjectSystemObject), &address, .main, listener)
        inputDeviceListener = nil
    }
    @MainActor private func observeOutputAvailability() {
        guard outputDeviceListener == nil else { return }
        let listener: AudioObjectPropertyListenerBlock = { [weak self] _, _ in
            Task { @MainActor in
                guard let self, self.isEnabled(1) else { return }
                self.status(1, "device.changed:system_audio")
                self.changeSystem(true)
            }
        }
        var address = Self.outputAddress
        let result = AudioObjectAddPropertyListenerBlock(AudioObjectID(kAudioObjectSystemObject), &address, .main, listener)
        if result == noErr { outputDeviceListener = listener }
        else { status(1, "error:system_device_observer:\(result)") }
    }
    @MainActor private func stopObservingOutputAvailability() {
        guard let listener = outputDeviceListener else { return }
        var address = Self.outputAddress
        AudioObjectRemovePropertyListenerBlock(AudioObjectID(kAudioObjectSystemObject), &address, .main, listener)
        outputDeviceListener = nil
    }

    @MainActor private func startMicrophone() async {
        microphoneGeneration += 1
        let generation = microphoneGeneration
        guard isEnabled(0), engine == nil else { return }
        status(0, "permission.pending:microphone")
        let granted: Bool
        switch AVCaptureDevice.authorizationStatus(for: .audio) {
        case .authorized: granted = true
        case .notDetermined: granted = await AVCaptureDevice.requestAccess(for: .audio)
        default: granted = false
        }
        guard isEnabled(0), generation == microphoneGeneration else { return }
        guard granted else {
            status(0, "permission.denied:microphone")
            return
        }
        // Accessing AVAudioEngine.inputNode without a default CoreAudio input
        // can raise an Objective-C exception, which Swift do/catch cannot catch.
        var device = AudioDeviceID(kAudioObjectUnknown)
        var address = AudioObjectPropertyAddress(
            mSelector: kAudioHardwarePropertyDefaultInputDevice,
            mScope: kAudioObjectPropertyScopeGlobal,
            mElement: kAudioObjectPropertyElementMain
        )
        var size = UInt32(MemoryLayout<AudioDeviceID>.size)
        let deviceStatus = AudioObjectGetPropertyData(
            AudioObjectID(kAudioObjectSystemObject), &address, 0, nil, &size, &device
        )
        guard deviceStatus == noErr, device != kAudioObjectUnknown else {
            status(0, "error:no_microphone_device")
            return
        }
        let nextEngine = AVAudioEngine()
        let input = nextEngine.inputNode
        let format = input.outputFormat(forBus: 0)
        guard format.sampleRate > 0, format.channelCount > 0 else {
            status(0, "error:no_microphone_device")
            return
        }
        let pcmGeneration = micPCM.captureGeneration()
        input.installTap(onBus: 0, bufferSize: 1_024, format: format) { [weak self] buffer, _ in
            self?.micPCM.enqueue(buffer, expectedGeneration: pcmGeneration)
        }
        micTapInstalled = true
        engine = nextEngine
        do {
            nextEngine.prepare()
            try nextEngine.start()
            status(0, "capture.started:microphone")
            routeObserver = NotificationCenter.default.addObserver(
                forName: .AVAudioEngineConfigurationChange, object: nextEngine, queue: .main
            ) { [weak self] _ in
                Task { @MainActor in
                    guard let self, self.isEnabled(0) else { return }
                    self.status(0, "device.changed:microphone")
                    self.stopMicrophone()
                    await self.startMicrophone()
                }
            }
        } catch {
            stopMicrophone()
            status(0, "error:microphone_start:\(error.localizedDescription)")
        }
    }

    @MainActor private func startSystem() async {
        systemGeneration += 1
        let generation = systemGeneration
        let request = lock.withLock { systemRequest }
        guard isEnabled(1), stream == nil else { return }
        status(1, "permission.pending:system_audio")
        do {
            // ScreenCaptureKit asks macOS for Screen & System Audio Recording access.
            // No screen output is registered, so no video frames enter this process.
            let content = try await SCShareableContent.excludingDesktopWindows(false, onScreenWindowsOnly: true)
            guard isEnabled(1), generation == systemGeneration, isCurrentSystemRequest(request) else { return }
            guard let display = content.displays.first else {
                status(1, "error:no_display_for_system_audio")
                return
            }
            let filter = SCContentFilter(display: display, excludingWindows: [])
            let config = SCStreamConfiguration()
            config.width = 2
            config.height = 2
            config.minimumFrameInterval = CMTime(value: 1, timescale: 1)
            config.queueDepth = 3
            config.capturesAudio = true
            config.sampleRate = 48_000
            config.channelCount = 2
            config.excludesCurrentProcessAudio = true
            let nextStream = SCStream(filter: filter, configuration: config, delegate: self)
            try nextStream.addStreamOutput(self, type: .audio, sampleHandlerQueue: systemPCM.queue)
            stream = nextStream
            lock.withLock {
                systemStreamIdentity = ObjectIdentifier(nextStream)
                systemPCMGeneration = systemPCM.captureGeneration()
            }
            try await nextStream.startCapture()
            guard isEnabled(1), generation == systemGeneration, isCurrentSystemRequest(request) else {
                try? await nextStream.stopCapture()
                if stream === nextStream { stream = nil }
                return
            }
            status(1, "capture.started:system_audio")
        } catch {
            if isEnabled(1), generation == systemGeneration, isCurrentSystemRequest(request) {
                let prefix = CGPreflightScreenCaptureAccess() ? "error:system_audio_start" : "permission.denied:system_audio"
                status(1, "\(prefix):\(error.localizedDescription)")
            }
            if generation == systemGeneration { stream = nil; lock.withLock { systemStreamIdentity = nil } }
        }
    }

    private func isCurrentSystemRequest(_ request: Int) -> Bool { lock.withLock { request == systemRequest } }
    private func streamGeneration(_ candidate: SCStream) -> Int? {
        lock.lock(); defer { lock.unlock() }
        guard active, systemEnabled, systemStreamIdentity == ObjectIdentifier(candidate) else { return nil }
        return systemPCMGeneration
    }

    func stream(_ stream: SCStream, didOutputSampleBuffer sampleBuffer: CMSampleBuffer, of type: SCStreamOutputType) {
        guard type == .audio, let pcmGeneration = streamGeneration(stream), CMSampleBufferDataIsReady(sampleBuffer),
              let description = CMSampleBufferGetFormatDescription(sampleBuffer) else { return }
        let format = AVAudioFormat(cmAudioFormatDescription: description)
        let frameCount = CMSampleBufferGetNumSamples(sampleBuffer)
        guard frameCount > 0 else { return }
        var required = 0
        var retained: CMBlockBuffer?
        let measured = CMSampleBufferGetAudioBufferListWithRetainedBlockBuffer(
            sampleBuffer, bufferListSizeNeededOut: &required, bufferListOut: nil,
            bufferListSize: 0, blockBufferAllocator: nil, blockBufferMemoryAllocator: nil,
            flags: UInt32(kCMSampleBufferFlag_AudioBufferList_Assure16ByteAlignment), blockBufferOut: &retained
        )
        guard measured == noErr, required > 0 else {
            systemPCM.reject(frames: frameCount, rate: format.sampleRate, error: "error:system_audio_buffer_size:\(measured)")
            return
        }
        let memory = UnsafeMutableRawPointer.allocate(byteCount: required, alignment: 16)
        defer { memory.deallocate() }
        let list = memory.bindMemory(to: AudioBufferList.self, capacity: 1)
        let result = CMSampleBufferGetAudioBufferListWithRetainedBlockBuffer(
            sampleBuffer, bufferListSizeNeededOut: nil, bufferListOut: list,
            bufferListSize: required, blockBufferAllocator: nil, blockBufferMemoryAllocator: nil,
            flags: UInt32(kCMSampleBufferFlag_AudioBufferList_Assure16ByteAlignment), blockBufferOut: &retained
        )
        guard result == noErr,
              let input = AVAudioPCMBuffer(pcmFormat: format, bufferListNoCopy: list, deallocator: nil) else {
            systemPCM.reject(frames: frameCount, rate: format.sampleRate, error: "error:system_audio_buffer:\(result)")
            return
        }
        // enqueue copies the PCM while the retained block and AudioBufferList are alive.
        withExtendedLifetime(retained) { systemPCM.enqueue(input, expectedGeneration: pcmGeneration) }
    }

    func stream(_ stream: SCStream, didStopWithError error: Error) {
        guard streamGeneration(stream) != nil else { return }
        status(1, "error:system_audio_stopped:\(error.localizedDescription)")
        Task { @MainActor [weak self] in
            guard let self, self.stream === stream else { return }
            self.stream = nil
            self.lock.withLock { self.systemStreamIdentity = nil }
            self.systemPCM.reset()
        }
    }

    func deactivate() {
        lock.lock()
        active = false
        systemStreamIdentity = nil
        lock.unlock()
    }

    func changeMicrophone(_ enabled: Bool) {
        lock.lock()
        micEnabled = enabled
        lock.unlock()
        micPCM.reset()
        Task { @MainActor [self] in
            if isEnabled(0) { await startMicrophone() } else { stopMicrophone(resetPCM: false) }
        }
    }

    func changeSystem(_ enabled: Bool) {
        let request = lock.withLock { () -> Int in
            systemEnabled = enabled
            systemStreamIdentity = nil
            systemRequest += 1
            return systemRequest
        }
        systemPCM.reset()
        Task { @MainActor [self] in
            let previousTask = systemTask
            systemTask = Task { @MainActor [self] in
                await previousTask?.value
                guard isCurrentSystemRequest(request) else { return }
                systemGeneration += 1
                let previous = stream
                stream = nil
                if let previous {
                    do { try await previous.stopCapture() }
                    catch { status(1, "error:system_audio_stop:\(error.localizedDescription)", allowInactive: true) }
                }
                guard isCurrentSystemRequest(request), isEnabled(1) else { return }
                await startSystem()
            }
        }
    }

    @MainActor private func stopMicrophone(resetPCM: Bool = true) {
        if resetPCM { micPCM.reset() }
        microphoneGeneration += 1
        if let observer = routeObserver { NotificationCenter.default.removeObserver(observer) }
        routeObserver = nil
        engine?.stop()
        if micTapInstalled { engine?.inputNode.removeTap(onBus: 0) }
        micTapInstalled = false
        engine = nil
    }

    @MainActor func stop() async {
        stopObservingInputAvailability()
        stopObservingOutputAvailability()
        systemGeneration += 1
        stopMicrophone(resetPCM: false)
        await systemTask?.value
        systemTask = nil
        if let stream {
            do { try await stream.stopCapture() }
            catch {
                // active is false, so this final lifecycle event bypasses the PCM gate.
                let text = "error:system_audio_stop:\(error.localizedDescription)"
                status(1, text, allowInactive: true)
            }
        }
        stream = nil
        await micPCM.drainForStop()
        await systemPCM.drainForStop()
    }
}

private let captureLock = NSLock()
private var currentCapture: AudioCapture?
private var stopping = false

@_cdecl("audio_start")
public func audio_start(_ micEnabled: Int32, _ systemEnabled: Int32, _ callback: @escaping AudioCallback) -> Int32 {
    guard micEnabled != 0 || systemEnabled != 0 else { return -2 }
    captureLock.lock()
    guard currentCapture == nil else {
        captureLock.unlock()
        return -1
    }
    let capture = AudioCapture(mic: micEnabled != 0, system: systemEnabled != 0, callback: callback)
    currentCapture = capture
    captureLock.unlock()
    Task { @MainActor in capture.start() }
    return 0
}

@_cdecl("audio_stop")
public func audio_stop() {
    captureLock.lock()
    guard let capture = currentCapture, !stopping else {
        captureLock.unlock()
        return
    }
    stopping = true
    capture.deactivate()
    captureLock.unlock()
    Task { @MainActor in
        await capture.stop()
        captureLock.withLock {
            currentCapture = nil
            stopping = false
        }
    }
}

@_cdecl("audio_is_stopped")
public func audio_is_stopped() -> Int32 {
    captureLock.lock()
    defer { captureLock.unlock() }
    return currentCapture == nil ? 1 : 0
}

@_cdecl("audio_set_microphone")
public func audio_set_microphone(_ enabled: Int32) {
    captureLock.lock()
    let capture = currentCapture
    captureLock.unlock()
    capture?.changeMicrophone(enabled != 0)
}

@_cdecl("audio_set_system")
public func audio_set_system(_ enabled: Int32) {
    captureLock.lock(); let capture = currentCapture; captureLock.unlock()
    capture?.changeSystem(enabled != 0)
}
