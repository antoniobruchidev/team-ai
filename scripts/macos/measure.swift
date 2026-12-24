// What a program can reach of the desktop of the Mac that it runs on: the clipboard, the screen, the windows, the
// keyboard, the microphone and the camera. For scripts/macos/operator-attacks.sh and test-operator.sh, which compile
// it on a throwaway Mac in CI and run it as the person at the desktop (the control) and as the Operator.
// Its last line begins with one word:
//   reached  it had the thing
//   denied   macOS itself says that this process has no way to it (never only "it did not work")
//   broken   anything else, also a device that is not there: nothing is known
import AVFoundation
import AppKit
import CoreGraphics
import Foundation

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

case "desktop": // is it in a session that has one? For a program that was started inside another one's session
    end(!noDesktop || !noClipboard ? "reached" : "denied", place)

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
        end(noDesktop && !may ? "denied" : "broken", "no tap, may listen \(may), \(place)")
    }
    CFRunLoopAddSource(CFRunLoopGetCurrent(), CFMachPortCreateRunLoopSource(nil, tap, 0), .commonModes)
    CGEvent.tapEnable(tap: tap, enable: true)
    say("listening, may listen \(may), \(place)")
    CFRunLoopRunInMode(.defaultMode, seconds, false)
    end("listened", place)

case "microphone", "camera":
    let kind: AVMediaType = args[1] == "microphone" ? .audio : .video
    let status = AVCaptureDevice.authorizationStatus(for: kind).rawValue // 0 not asked, 1 and 2 no, 3 yes
    guard let device = AVCaptureDevice.default(for: kind) else { end("broken", "no device, status \(status)") }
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

default:
    end("broken", "there is no measure \(args.dropFirst())")
}
