import Foundation
import EventKit
import CryptoKit
import AppKit

typealias CalendarCallback = @convention(c) (UInt64, UnsafePointer<CChar>?) -> Void
// The store and all its objects belong to one queue. No event objects cross FFI.
enum LocalCalendar {
    static let queue = DispatchQueue(label: "dev.local.yeoul.calendar")
    static var store: EKEventStore?
    static var generation: UInt64 = 0
    static func hash(_ text: String) -> String { SHA256.hash(data: Data(text.utf8)).map { String(format: "%02x", $0) }.joined() }
    static func clean(_ text: String?, _ limit: Int) -> String {
        String((text ?? "").unicodeScalars.filter { !CharacterSet.controlCharacters.contains($0) }.prefix(limit)).trimmingCharacters(in: .whitespacesAndNewlines)
    }
    static func authorization() -> String {
        let status = EKEventStore.authorizationStatus(for: .event)
        if #available(macOS 14.0, *) {
            if status == .fullAccess { return "authorized" }
            if status == .writeOnly { return "write_only" }
        } else if status == .authorized { return "authorized" }
        switch status { case .notDetermined: return "not_determined"; case .denied: return "denied"; case .restricted: return "restricted"; default: return "unavailable" }
    }
    static func approvedURL(_ url: URL?) -> URL? {
        guard let url, url.scheme?.lowercased() == "https", url.user == nil, url.password == nil, (url.port == nil || url.port == 443), let host = url.host?.lowercased(), url.absoluteString.count <= 4096 else { return nil }
        let roots = ["teams.microsoft.com", "teams.live.com", "meet.google.com", "zoom.us", "webex.com", "app.slack.com"]
        return roots.contains(where: { host == $0 || host.hasSuffix("." + $0) }) ? url : nil
    }
    static func meetingURL(_ event: EKEvent) -> String? {
        if let url = approvedURL(event.url) { return url.absoluteString }
        // Notes are inspected locally for a supported link only; their text is never returned.
        let text = String(((event.location ?? "") + "\n" + (event.notes ?? "")).prefix(65536))
        guard let detector = try? NSDataDetector(types: NSTextCheckingResult.CheckingType.link.rawValue) else { return nil }
        for result in detector.matches(in: text, range: NSRange(text.startIndex..., in: text)) {
            if let url = approvedURL(result.url) { return url.absoluteString }
        }
        return nil
    }
    static func read(_ selected: Set<String>?, now: Date) -> [String: Any] {
        let permission = authorization()
        var result: [String: Any] = ["authorization":permission,"calendars":[],"events":[],"readAt":now.timeIntervalSince1970,"truncated":false]
        guard permission == "authorized" else { return result }
        if store == nil { store = EKEventStore() }
        guard let store else { return result }
        let calendars = store.calendars(for: .event).filter { $0.type != .birthday }
        result["calendars"] = calendars.map { ["key": hash($0.calendarIdentifier), "title":clean($0.title,200), "source":clean($0.source.title,120)] }.sorted { ($0["title"] ?? "") < ($1["title"] ?? "") }
        let chosen = calendars.filter { selected == nil || selected!.contains(hash($0.calendarIdentifier)) }
        guard !chosen.isEmpty else { return result }
        // Calendar arithmetic follows local DST; event values remain absolute instants.
        let until = Calendar.current.date(byAdding: .day, value: 7, to: now) ?? now.addingTimeInterval(604800)
        let predicate = store.predicateForEvents(withStart: now.addingTimeInterval(-7200), end: until, calendars: chosen)
        var seen = Set<String>(), items = [[String: Any]]()
        for event in store.events(matching: predicate).sorted(by: { $0.startDate < $1.startDate }) {
            let declined = event.attendees?.contains { $0.isCurrentUser && $0.participantStatus == .declined } ?? false
            guard event.status != .canceled, !declined, event.endDate > now,
                  event.startDate.timeIntervalSince1970.isFinite, event.endDate.timeIntervalSince1970.isFinite,
                  event.endDate > event.startDate else { continue }
            let calendarKey = hash(event.calendar.calendarIdentifier)
            let occurrence = (event.hasRecurrenceRules || event.isDetached) ? event.occurrenceDate?.timeIntervalSince1970 : nil
            let key = hash(calendarKey + ":" + event.calendarItemIdentifier + ":" + (occurrence.map { String($0) } ?? "single"))
            guard seen.insert(key).inserted else { continue }
            var item: [String: Any] = ["key":key,"calendarKey":calendarKey,"title":clean(event.title,200),"start":event.startDate.timeIntervalSince1970,"end":event.endDate.timeIntervalSince1970,"allDay":event.isAllDay]
            if let url = meetingURL(event) { item["joinUrl"] = url }
            items.append(item)
            if items.count >= 200 { result["truncated"] = true; break }
        }
        result["events"] = items
        return result
    }
    static func deliver(_ id: UInt64, _ callback: CalendarCallback, _ result: [String: Any]) {
        let data = (try? JSONSerialization.data(withJSONObject: result, options: [.sortedKeys])) ?? Data("{}".utf8)
        String(decoding:data,as:UTF8.self).withCString { callback(id,$0) }
    }
}

@_cdecl("meeting_calendar_read")
func meeting_calendar_read(_ id: UInt64, _ requestAccess: Int32, _ selectedJSON: UnsafePointer<CChar>?, _ callback: @escaping CalendarCallback) {
    let selectedString = selectedJSON.map { String(cString:$0) } ?? "null"
    LocalCalendar.queue.async {
        if requestAccess == -1 { LocalCalendar.deliver(id,callback,["authorization":LocalCalendar.authorization(),"calendars":[],"events":[],"readAt":Date().timeIntervalSince1970,"truncated":false]);return }
        let selected = (try? JSONSerialization.jsonObject(with:Data(selectedString.utf8))) as? [String]
        let generation = LocalCalendar.generation
        let finish = {
            guard generation == LocalCalendar.generation else { LocalCalendar.deliver(id,callback,["authorization":"unavailable","calendars":[],"events":[],"readAt":Date().timeIntervalSince1970,"truncated":false]);return }
            LocalCalendar.deliver(id,callback,LocalCalendar.read(selected.map { Set($0) },now:Date()))
        }
        let status = LocalCalendar.authorization()
        guard requestAccess == 1 && ["not_determined","write_only"].contains(status) else { finish();return }
        if LocalCalendar.store == nil { LocalCalendar.store = EKEventStore() }
        guard let store = LocalCalendar.store else { finish();return }
        let completion: (Bool,Error?) -> Void = { _,_ in LocalCalendar.queue.async { store.reset();finish() } }
        if #available(macOS 14.0, *) { store.requestFullAccessToEvents(completion:completion) }
        else { store.requestAccess(to:.event,completion:completion) }
    }
}

@_cdecl("meeting_calendar_open_url")
func meeting_calendar_open_url(_ value: UnsafePointer<CChar>?) -> Int32 {
    guard let value, let url = LocalCalendar.approvedURL(URL(string:String(cString:value))) else { return 0 }
    return NSWorkspace.shared.open(url) ? 1 : 0
}

@_cdecl("meeting_calendar_forget")
func meeting_calendar_forget() {
    LocalCalendar.queue.async { LocalCalendar.generation &+= 1;LocalCalendar.store?.reset();LocalCalendar.store = nil }
}
