import Foundation
@main struct MeetingActivityTests {
    static func main() {
        if CommandLine.arguments.contains("--observe") {
            let value=MeetingActivityProbe.observation()
            let data=try! JSONSerialization.data(withJSONObject:value,options:[.sortedKeys])
            print(String(decoding:data,as:UTF8.self));return
        }
        for (bundle,app) in [("us.zoom.xos","zoom"),("us.zoom.xos.helper","zoom"),("com.microsoft.teams2","teams"),("com.microsoft.teams2.helper","teams"),("Cisco-Systems.Spark","webex"),("com.cisco.webex.Meetings","webex"),("com.tinyspeck.slackmacgap.helper","slack")] {precondition(MeetingActivityProbe.appID(bundle)==app)}
        for bundle in ["dev.local.yeoul-captions","com.google.Chrome","us.zoom.xosfake","com.microsoft.teams2fake","unknown","com.webex.meetingmanagerfake"] {precondition(MeetingActivityProbe.appID(bundle)==nil)}
        let observation=MeetingActivityProbe.observation()
        precondition(Set(observation.keys)==Set(["supported","complete","active_apps"]))
        precondition((observation["active_apps"] as? [String] ?? []).allSatisfy{["zoom","teams","webex","slack"].contains($0)})
        print("10 bundle boundary cases and actual read-only Core Audio probe passed.")
    }
}
