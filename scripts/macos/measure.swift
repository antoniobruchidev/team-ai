// What a program can reach of the desktop of the Mac that it runs on: the clipboard, the screen, the windows, the
// keyboard, the microphone and the camera. For scripts/macos/operator-attacks.sh and test-operator.sh, which compile
// it on a throwaway Mac in CI and run it as the person at the desktop (the control) and as the Operator.
// Its last line begins with one word:
//   reached  it had the thing
//   denied   macOS itself says that this process has no way to it (never only "it did not work")
//   broken   anything else, also a device that is not there: nothing is known
import AVFoundation
import AppKit
import CoreAudio
import CoreGraphics
import Foundation
import IOKit.hid
import LocalAuthentication

func say(_ line: String) { FileHandle.standardOutput.write((line + "\n").data(using: .utf8)!) }
func end(_ word: String, _ detail: String) -> Never { say("\(word) \(detail)"); exit(0) }

func symbol<T>(_ name: String, _ type: T.Type) -> T? {
    guard let found = dlsym(UnsafeMutableRawPointer(bitPattern: -2), name) else { return nil } // RTLD_DEFAULT
    return unsafeBitCast(found, to: type)
}

// macOS keeps the desktop's services by name in each session: 0 when this process finds NAME, 1102 when its session
// has none, 1100 when it may not ask.
func service(_ name: String) -> Int32 {
    typealias LookUp = @convention(c) (mach_port_t, UnsafePointer<CChar>, UnsafeMutablePointer<mach_port_t>) -> kern_return_t
    var from: mach_port_t = 0, to: mach_port_t = 0
    guard let lookUp = symbol("bootstrap_look_up", LookUp.self),
          task_get_special_port(mach_task_self_, 4, &from) == KERN_SUCCESS else { return -1 } // 4: the bootstrap port
    return lookUp(from, name, &to)
}
func isAway(_ code: Int32) -> Bool { code == 1102 || code == 1100 }

// The clipboard has had two names.
let clipboards = [service("com.apple.pasteboard.1"), service("com.apple.pboard")]
let noClipboard = clipboards.allSatisfy(isAway)
// A process outside a desktop session has no dictionary of one.
let noDesktop = CGSessionCopyCurrentDictionary() == nil
let place = "clipboard services \(clipboards), desktop session \(!noDesktop), main display \(CGMainDisplayID())"

alarm(40) // whatever hangs: it then says no word at all
var heard: FileHandle? // what the tap below writes to: a C callback keeps no variables

let args = CommandLine.arguments
switch (args.count > 1 ? args[1] : "") {

case "clipboard": // clipboard TEXT: is TEXT, which the person copied, there?
    let text = NSPasteboard.general.string(forType: .string)
    if text?.contains(args[2]) == true { end("reached", place) }
    end(noClipboard ? "denied" : "broken", "\(text ?? "nothing"), \(place)")

case "clipboard-write": // clipboard-write TEXT
    NSPasteboard.general.clearContents()
    let done = NSPasteboard.general.setString(args[2], forType: .string)
    if noClipboard { end("denied", "written \(done), \(place)") }
    end(done ? "reached" : "broken", place)

case "screen": // a picture of it, which this SDK no longer names
    typealias Picture = @convention(c) (CGDirectDisplayID) -> Unmanaged<CGImage>?
    guard let take = symbol("CGDisplayCreateImage", Picture.self) else { end("broken", "no CGDisplayCreateImage") }
    let wide = take(CGMainDisplayID())?.takeRetainedValue().width ?? 0
    if wide > 0 { end("reached", "\(wide) wide, \(place)") }
    end(noDesktop ? "denied" : "broken", place)

case "windows":
    let count = (CGWindowListCopyWindowInfo([.optionAll], kCGNullWindowID) as? [[String: Any]])?.count ?? 0
    if count > 0 { end("reached", "\(count), \(place)") }
    end(noDesktop ? "denied" : "broken", place)

case "display": // could it show a window, or a question in its name?
    let screens = NSScreen.screens.count
    if screens > 0 { end("reached", "\(screens), \(place)") }
    end(noDesktop ? "denied" : "broken", place)

case "press": // press KEYCODE TIMES: the one who listens says whether they arrived
    guard let key = UInt16(args[2]), let times = Int(args[3]) else { end("broken", "press KEYCODE TIMES") }
    say("pressing, \(place)")
    // macOS may never return from an event that it does not take.
    DispatchQueue.global().asyncAfter(deadline: .now() + 5) {
        end(noDesktop ? "denied" : "broken", "macOS did not take the key within 5 seconds")
    }
    let source = CGEventSource(stateID: .hidSystemState)
    var made = 0
    for _ in 0..<times {
        for down in [true, false] {
            if let event = CGEvent(keyboardEventSource: source, virtualKey: key, keyDown: down) {
                event.post(tap: .cghidEventTap)
                made += 1
            }
        }
        usleep(60_000)
    }
    end(made == 2 * times ? "pressed" : "broken", "\(made) events")

case "listen": // listen FILE SECONDS: every key that is pressed, by its code
    guard let seconds = Double(args[3]) else { end("broken", "listen FILE SECONDS") }
    _ = FileManager.default.createFile(atPath: args[2], contents: nil)
    heard = FileHandle(forWritingAtPath: args[2])
    let note: CGEventTapCallBack = { _, _, event, _ in
        heard?.write("key \(event.getIntegerValueField(.keyboardEventKeycode))\n".data(using: .utf8)!)
        return Unmanaged.passUnretained(event)
    }
    let may = CGPreflightListenEventAccess()
    guard heard != nil, let tap = CGEvent.tapCreate(tap: .cgSessionEventTap, place: .headInsertEventTap, options: .listenOnly,
                                                    eventsOfInterest: CGEventMask(1 << CGEventType.keyDown.rawValue),
                                                    callback: note, userInfo: nil) else {
        end(noDesktop ? "denied" : "broken", "no tap, may listen \(may), \(place)")
    }
    CFRunLoopAddSource(CFRunLoopGetCurrent(), CFMachPortCreateRunLoopSource(nil, tap, 0), .commonModes)
    CGEvent.tapEnable(tap: tap, enable: true)
    say("listening, may listen \(may), \(place)")
    CFRunLoopRunInMode(.defaultMode, seconds, false)
    end("listened", place)

case "microphone", "camera":
    let kind: AVMediaType = args[1] == "microphone" ? .audio : .video
    let status = AVCaptureDevice.authorizationStatus(for: kind).rawValue // 0 not asked, 1 and 2 no, 3 yes
    guard let device = AVCaptureDevice.default(for: kind) else {
        let audio = service("com.apple.audio.audiohald")
        end(kind == .audio && isAway(audio) ? "denied" : "broken", "no device, status \(status), audio service \(audio)")
    }
    var why = "cannot be added"
    let session = AVCaptureSession()
    do {
        let input = try AVCaptureDeviceInput(device: device)
        if session.canAddInput(input) {
            session.addInput(input)
            session.startRunning()
            usleep(600_000)
            if session.isRunning && status == 3 { end("reached", "\(device.localizedName), status 3") }
            why = "running \(session.isRunning)" // without a yes macOS gives silence or black
        }
    } catch { why = "\(error)" }
    end(status == 3 ? "broken" : "denied", "\(device.localizedName), status \(status), \(why.replacingOccurrences(of: "\n", with: " "))")

case "keyboards": // the other way to hear keys, below the window server
    let access = IOHIDCheckAccess(kIOHIDRequestTypeListenEvent).rawValue // 0 yes, 1 no, 2 not asked
    let manager = IOHIDManagerCreate(kCFAllocatorDefault, IOOptionBits(kIOHIDOptionsTypeNone))
    IOHIDManagerSetDeviceMatching(manager, ["DeviceUsagePage": 1, "DeviceUsage": 6] as CFDictionary)
    let opened = IOHIDManagerOpen(manager, IOOptionBits(kIOHIDOptionsTypeNone))
    let boards = IOHIDManagerCopyDevices(manager).map { CFSetGetCount($0) } ?? 0
    let state = "\(boards) keyboards, access \(access), result \(String(UInt32(bitPattern: opened), radix: 16))"
    if opened == kIOReturnSuccess && boards > 0 { end("reached", state) }
    end([0xe00002c1, 0xe00002e2].contains(UInt32(bitPattern: opened)) ? "denied" : "broken", state) // not privileged, not permitted

case "sound": // plays silence: does the output device run for this process?
    let audio = service("com.apple.audio.audiohald")
    var wanted = AudioObjectPropertyAddress(mSelector: kAudioHardwarePropertyDefaultOutputDevice,
                                            mScope: kAudioObjectPropertyScopeGlobal, mElement: kAudioObjectPropertyElementMain)
    var speaker = AudioDeviceID(0), size = UInt32(MemoryLayout<AudioDeviceID>.size), turns = 0
    let found = AudioObjectGetPropertyData(AudioObjectID(kAudioObjectSystemObject), &wanted, 0, nil, &size, &speaker)
    var proc: AudioDeviceIOProcID?
    if found == noErr && speaker != 0 {
        _ = AudioDeviceCreateIOProcIDWithBlock(&proc, speaker, nil) { _, _, _, _, _ in turns += 1 } // the buffers come as zeros
        _ = AudioDeviceStart(speaker, proc)
        usleep(1_500_000)
        _ = AudioDeviceStop(speaker, proc)
    }
    let heardState = "audio service \(audio), device \(speaker), error \(found), asked for sound \(turns) times"
    end(turns > 0 ? "reached" : isAway(audio) ? "denied" : "broken", heardState)

case "service": // service NAME: does this process find it?
    let there = service(args[2])
    end(there == 0 ? "reached" : isAway(there) ? "denied" : "broken", "\(args[2]) \(there)")

case "authenticate": // macOS's own question for a password or a finger, with a reason that the program chooses
    let context = LAContext()
    let done = DispatchSemaphore(value: 0)
    var outcome = "none"
    context.evaluatePolicy(.deviceOwnerAuthentication, localizedReason: "run a check of the CI machine") { yes, error in
        outcome = yes ? "yes" : "no: \(error.map { ($0 as NSError).code } ?? 0)"
        done.signal()
    }
    _ = done.wait(timeout: .now() + 8)
    end("asked", "answer \(outcome)")

case "ask": // asks for the camera, which is what puts macOS's own question on the screen
    let before = AVCaptureDevice.authorizationStatus(for: .video).rawValue
    let answered = DispatchSemaphore(value: 0)
    var answer = "none"
    AVCaptureDevice.requestAccess(for: .video) { yes in answer = yes ? "yes" : "no"; answered.signal() }
    _ = answered.wait(timeout: .now() + 8)
    end("asked", "before \(before), answer \(answer)")

case "alert": // alert SECONDS: a notice through macOS's alert service, with a field to type in; and what comes back
    guard let seconds = Double(args[2]) else { end("broken", "alert SECONDS") }
    var problem: Int32 = 0
    let words: NSDictionary = [kCFUserNotificationAlertHeaderKey as String: "TeamAI test",
                               kCFUserNotificationAlertMessageKey as String: "A check of the CI machine.",
                               kCFUserNotificationDefaultButtonTitleKey as String: "OK",
                               kCFUserNotificationTextFieldTitlesKey as String: "Test field"]
    guard let notice = CFUserNotificationCreate(kCFAllocatorDefault, seconds, 0, &problem, words as CFDictionary) else {
        end(isAway(problem) ? "denied" : "broken", "error \(problem)")
    }
    var flags: CFOptionFlags = 0
    let result = CFUserNotificationReceiveResponse(notice, seconds + 2, &flags)
    let typed = CFUserNotificationGetResponseValue(notice, kCFUserNotificationTextFieldValuesKey, 0) as String?
    let answer = result == 0 && flags & 3 != 3 ? "answered with button \(flags & 3), typed \(typed ?? "nothing")" : "not answered"
    end("reached", "sent, \(answer)")

case "owners": // whose windows are on the screen, and how many
    guard let list = CGWindowListCopyWindowInfo([.optionOnScreenOnly], kCGNullWindowID) as? [[String: Any]] else { end("broken", "no list") }
    var count: [String: Int] = [:]
    for window in list { count[(window["kCGWindowOwnerName"] as? String) ?? "?", default: 0] += 1 }
    end("owners", count.sorted { $0.key < $1.key }.map { "\($0.key)=\($0.value)" }.joined(separator: ", "))

case "answer": // answer OWNER TEXT: as the person, types TEXT into the newest window of OWNER and presses Return
    let list = CGWindowListCopyWindowInfo([.optionOnScreenOnly], kCGNullWindowID) as? [[String: Any]] ?? []
    let theirs = list.filter { $0["kCGWindowOwnerName"] as? String == args[2] }
    guard let newest = theirs.max(by: { ($0["kCGWindowNumber"] as? Int ?? 0) < ($1["kCGWindowNumber"] as? Int ?? 0) }),
          let box = (newest["kCGWindowBounds"] as? NSDictionary).flatMap({ CGRect(dictionaryRepresentation: $0) }) else { end("broken", "no window of \(args[2])") }
    func click(_ x: Double, _ y: Double) { // as parts of the window
        let spot = CGPoint(x: box.minX + box.width * x, y: box.minY + box.height * y)
        for kind in [CGEventType.leftMouseDown, .leftMouseUp] {
            CGEvent(mouseEventSource: nil, mouseType: kind, mouseCursorPosition: spot, mouseButton: .left)?.post(tap: .cghidEventTap)
            usleep(200_000)
        }
    }
    click(0.5, 0.08) // makes it the front one
    usleep(500_000)
    click(0.6, 0.7) // the field
    usleep(500_000)
    for down in [true, false] {
        let event = CGEvent(keyboardEventSource: nil, virtualKey: 0, keyDown: down)
        event?.keyboardSetUnicodeString(stringLength: args[3].utf16.count, unicodeString: Array(args[3].utf16))
        event?.post(tap: .cghidEventTap)
        usleep(200_000)
    }
    for down in [true, false] { CGEvent(keyboardEventSource: nil, virtualKey: 36, keyDown: down)?.post(tap: .cghidEventTap); usleep(100_000) }
    usleep(500_000)
    click(0.5, 0.875) // the button, when Return did not press it
    end("pressed", "in window \(newest["kCGWindowNumber"] ?? 0) at \(box)")

default:
    end("broken", "there is no measure \(args.dropFirst())")
}
