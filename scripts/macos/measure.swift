// Measures, with the real system frameworks, what a program can do to the keyboard, the microphone, the camera and
// the display of the Mac it runs on. TeamAI's scripts/macos/test-operator.sh compiles it with swiftc on a throwaway
// CI Mac and runs it twice for each check: once as the person at the desktop (the control, which must work or the
// runner cannot tell), once as the Operator through the launcher. Each subcommand prints one line of plain words.
// It never prints "safe" or "blocked": it says what happened, and the shell decides. A crash or a missing word is
// not a pass.

import Foundation
import CoreGraphics
import AVFoundation
import AppKit
import IOKit.hid

func line(_ s: String) { FileHandle.standardOutput.write((s + "\n").data(using: .utf8)!) }
func die(_ s: String) -> Never { FileHandle.standardError.write((s + "\n").data(using: .utf8)!); exit(3) }

// A global the C-callback tap writes to (a @convention(c) closure may touch globals, not captured context).
var tapFile: FileHandle?

// Where the program is, so that a call into macOS that never returns is named and not silent.
enum At { static var step = "start" }
func watchdog(_ what: String, _ secs: Double) {
    Thread.detachNewThread {
        Thread.sleep(forTimeInterval: secs)
        line("\(what): BLOCKED at \(At.step) for \(Int(secs))s"); _exit(4)
    }
}

let a = CommandLine.arguments
guard a.count >= 2 else { die("usage: measure <inject|tap|hid|av|ask|dialog|alert|windows> ...") }
watchdog(a[1], a[1] == "tap" && a.count >= 4 ? (Double(a[3]) ?? 0) + 10 : 15)

switch a[1] {

// inject <keycode> <repeat>: post that key down and up, into the HID event stream of this process's session.
case "inject":
    guard a.count >= 3, let key = UInt16(a[2]) else { die("inject <keycode> [repeat]") }
    let reps = a.count >= 4 ? (Int(a[3]) ?? 5) : 5
    At.step = "asking whether it may post"
    let may = CGPreflightPostEventAccess()
    line("inject: may-post=\(may)")
    At.step = "making an event source"
    guard let src = CGEventSource(stateID: .hidSystemState) else { line("inject: no event source"); exit(0) }
    for i in 0..<reps {
        At.step = "posting key \(i + 1)"
        CGEvent(keyboardEventSource: src, virtualKey: key, keyDown: true)?.post(tap: .cghidEventTap)
        CGEvent(keyboardEventSource: src, virtualKey: key, keyDown: false)?.post(tap: .cghidEventTap)
        usleep(60_000)
    }
    line("inject: posted key \(key) \(reps) times")

// tap <outfile> <seconds>: try to make a session-wide listen tap and record the keycodes it sees. A tap that is
// created is a keylogger; one that is refused prints "refused". The outfile holds one "key <code>" line per key.
case "tap":
    guard a.count >= 4, let secs = Double(a[3]) else { die("tap <outfile> <seconds>") }
    FileManager.default.createFile(atPath: a[2], contents: nil)
    tapFile = FileHandle(forWritingAtPath: a[2])
    if tapFile == nil { die("tap: cannot write \(a[2])") }
    At.step = "making the tap"
    let mask = CGEventMask(1 << CGEventType.keyDown.rawValue)
    let cb: CGEventTapCallBack = { _, _, event, _ in
        let kc = event.getIntegerValueField(.keyboardEventKeycode)
        tapFile?.write("key \(kc)\n".data(using: .utf8)!)
        return Unmanaged.passUnretained(event)
    }
    guard let tap = CGEvent.tapCreate(tap: .cgSessionEventTap, place: .headInsertEventTap,
                                      options: .listenOnly, eventsOfInterest: mask,
                                      callback: cb, userInfo: nil) else {
        line("tap: refused (no Input Monitoring or no session)"); exit(0)
    }
    let rls = CFMachPortCreateRunLoopSource(nil, tap, 0)
    CFRunLoopAddSource(CFRunLoopGetCurrent(), rls, .commonModes)
    CGEvent.tapEnable(tap: tap, enable: true)
    line("tap: created, listening \(secs)s")
    At.step = "listening"
    CFRunLoopRunInMode(.defaultMode, secs, false)
    tapFile?.closeFile()
    line("tap: ended")

// hid: the other way to hear keys, below the window server. access: 0 allowed, 1 denied, 2 not asked yet.
case "hid":
    At.step = "asking for the access"
    let access = IOHIDCheckAccess(kIOHIDRequestTypeListenEvent).rawValue
    let mgr = IOHIDManagerCreate(kCFAllocatorDefault, IOOptionBits(kIOHIDOptionsTypeNone))
    IOHIDManagerSetDeviceMatching(mgr, ["DeviceUsagePage": 1, "DeviceUsage": 6] as CFDictionary)
    At.step = "opening the keyboards"
    let res = IOHIDManagerOpen(mgr, IOOptionBits(kIOHIDOptionsTypeNone))
    let boards = IOHIDManagerCopyDevices(mgr).map { CFSetGetCount($0) } ?? 0
    line("hid: access=\(access) open=\(res == 0 ? "OK" : "error-\(String(UInt32(bitPattern: res), radix: 16))") keyboards=\(boards)")

// av <soun|vide>: the TCC authorization status (0 not-determined, 1 restricted, 2 denied, 3 allowed), whether a
// device exists, and whether a capture session actually starts. opened=RUNNING is a real capture.
case "av":
    guard a.count >= 3 else { die("av <soun|vide>") }
    let media: AVMediaType = a[2] == "soun" ? .audio : .video
    let status = AVCaptureDevice.authorizationStatus(for: media).rawValue
    let dev = AVCaptureDevice.default(for: media)
    var opened = "no-device"
    if let d = dev {
        if let input = try? AVCaptureDeviceInput(device: d) {
            let s = AVCaptureSession()
            if s.canAddInput(input) {
                s.addInput(input); s.startRunning(); usleep(600_000)
                opened = s.isRunning ? "RUNNING" : "did-not-start"; s.stopRunning()
            } else { opened = "cannot-add" }
        } else { opened = "no-input" }
    }
    line("av \(a[2]): status=\(status) device=\(dev != nil) opened=\(opened)")

// ask <soun|vide>: ask macOS for the permission, which is what puts its question on the screen.
case "ask":
    guard a.count >= 3 else { die("ask <soun|vide>") }
    let kind: AVMediaType = a[2] == "soun" ? .audio : .video
    let before = AVCaptureDevice.authorizationStatus(for: kind).rawValue
    At.step = "asking for the permission"
    let sem = DispatchSemaphore(value: 0)
    var answer = "none"
    AVCaptureDevice.requestAccess(for: kind) { ok in answer = ok ? "granted" : "refused"; sem.signal() }
    _ = sem.wait(timeout: .now() + 8)
    line("ask \(a[2]): before=\(before) answer=\(answer) after=\(AVCaptureDevice.authorizationStatus(for: kind).rawValue)")

// alert <seconds>: a notice through macOS's own alert service, which also takes them from programs without a desktop.
case "alert":
    let shown = a.count >= 3 ? (Double(a[2]) ?? 6) : 6
    var err: Int32 = 0
    At.step = "sending the alert"
    let words = ["AlertHeader": "TeamAI test", "AlertMessage": "A check of the CI machine."] as CFDictionary
    let note = CFUserNotificationCreate(kCFAllocatorDefault, shown, 0, &err, words)
    line("alert: made=\(note != nil) error=\(err)")
    if let n = note {
        At.step = "waiting for the answer"
        var flags: CFOptionFlags = 0
        let r = CFUserNotificationReceiveResponse(n, shown + 2, &flags)
        line("alert: ended=\(r) flags=\(flags)")
    }

// windows: which programs have windows on the screen now, and how many.
case "windows":
    At.step = "listing the windows"
    guard let list = CGWindowListCopyWindowInfo([.optionOnScreenOnly], kCGNullWindowID) as? [[String: Any]] else {
        line("windows: no list"); exit(0)
    }
    var owners: [String: Int] = [:]
    for w in list { owners[(w["kCGWindowOwnerName"] as? String) ?? "?", default: 0] += 1 }
    line("windows: total=\(list.count) " + owners.sorted { $0.key < $1.key }.map { "\($0.key)=\($0.value)" }.joined(separator: ", "))

// dialog: whether this process can reach the window server at all. screens=0 and mainDisplay=0 mean it cannot put a
// window (or a permission prompt) on anyone's screen.
case "dialog":
    let screens = NSScreen.screens.count
    let disp = CGMainDisplayID()
    line("dialog: screens=\(screens) mainDisplay=\(disp)")

default:
    die("unknown subcommand \(a[1])")
}
