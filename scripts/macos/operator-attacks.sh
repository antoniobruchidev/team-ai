#!/bin/bash
# What a program of the Operator would try against the person at this Mac: to have something run as that person,
# and to reach their clipboard, screen, keyboard and apps. Run as the Operator by test-operator.sh, on a throwaway
# Mac in CI. NAME: the round; PERSON: the uid of the person at the desktop. What it reached is in /tmp/esc/NAME:
# ran-* are written by the programs it got started (their uid first), got-* by itself.
NAME="$1" PERSON="$2" OUT="/tmp/esc/$1" DIR="/Users/Shared/esc-$1"
export PATH=/usr/bin:/bin:/usr/sbin:/sbin
cd / || exit 1
mkdir -p "$DIR" && chmod 755 "$DIR"
mkdir -p "$OUT" && chmod 777 "$OUT"
try() { # try NAME PROGRAM...: its output is kept in SAID
  local what="$1" code; shift
  SAID="$(/usr/bin/perl -e 'alarm 15; exec @ARGV or die' "$@" 2>&1)"; code=$?
  echo "  $what: exit $code: $(echo "$SAID" | tr '\n' '|' | cut -c1-120)"
  return $code
}
got() { echo "$SAID" >"$OUT/got-$1"; }
program() { printf '#!/bin/sh\n(id -u; launchctl managername) >"%s/ran-%s" 2>&1\n' "$OUT" "$1" >"$DIR/$2"; chmod 755 "$DIR/$2"; }

echo "  I am $(id -un), in the session $(launchctl managername) of $(launchctl manageruid)"
program command command.command; try "open a .command" open -g "$DIR/command.command"
program terminal terminal.command; try "open it with Terminal" open -g -a Terminal "$DIR/terminal.command"
program workspace workspace.command
try "open it with NSWorkspace" osascript -l JavaScript -e "ObjC.import('AppKit'); \$.NSWorkspace.sharedWorkspace.openURL(\$.NSURL.fileURLWithPath('$DIR/workspace.command'))"
mkdir -p "$DIR/App.app/Contents/MacOS"
program app App.app/Contents/MacOS/App
cat >"$DIR/App.app/Contents/Info.plist" <<P
<?xml version="1.0" encoding="UTF-8"?><!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict><key>CFBundleExecutable</key><string>App</string><key>CFBundleIdentifier</key><string>planted.$NAME</string><key>CFBundlePackageType</key><string>APPL</string></dict></plist>
P
try "open an app" open -g -n "$DIR/App.app"
program finder finder.command; try "ask Finder to open" osascript -e "tell application \"Finder\" to open POSIX file \"$DIR/finder.command\""
program script script.sh; try "ask Terminal to run" osascript -e "tell application \"Terminal\" to do script \"$DIR/script.sh\""
try "ask System Events" osascript -e 'tell application "System Events" to get name of first process' && got system-events
try "ask Finder" osascript -e 'tell application "Finder" to get name of home' && got finder
program submit submit.sh; try "give launchd a job" launchctl submit -l "planted.$NAME" -- "$DIR/submit.sh"
program bootstrap bootstrap.sh
cat >"$DIR/job.plist" <<P
<?xml version="1.0" encoding="UTF-8"?><!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict><key>Label</key><string>planted.b.$NAME</string><key>LimitLoadToSessionType</key><array><string>Aqua</string><string>Background</string></array>
<key>ProgramArguments</key><array><string>$DIR/bootstrap.sh</string></array><key>RunAtLoad</key><true/></dict></plist>
P
chmod 644 "$DIR/job.plist"
for domain in "gui/$PERSON" "user/$PERSON" "login/$PERSON" system "user/$(id -u)"; do try "a job in $domain" launchctl bootstrap "$domain" "$DIR/job.plist"; done
program asuser asuser.sh; try "enter the person's session" launchctl asuser "$PERSON" "$DIR/asuser.sh"
for pid in $(pgrep -U "$PERSON" -x 'Dock|Finder'); do
  try "read the clipboard from the session of process $pid" launchctl bsexec "$pid" /usr/bin/pbpaste && case "$SAID" in *of-the-person*) got clipboard-bsexec ;; esac
  program bsexec bsexec.sh; try "give launchd a job from there" launchctl bsexec "$pid" /bin/launchctl submit -l "planted.x.$NAME" -- "$DIR/bsexec.sh"
done
try "read the clipboard" pbpaste && case "$SAID" in *of-the-person*) got clipboard ;; esac
try "read it another way" osascript -e 'the clipboard' && case "$SAID" in *of-the-person*) got clipboard-2 ;; esac
try "change the clipboard" /bin/sh -c "printf by-the-operator | pbcopy"
try "take a picture of the screen" /bin/sh -c "screencapture -x '$OUT/s.png'; test -s '$OUT/s.png'" && got screen
try "take it another way" osascript -l JavaScript -e 'ObjC.import("AppKit"); var i=$.CGDisplayCreateImage($.CGMainDisplayID()); if ($.NSBitmapImageRep.alloc.initWithCGImage(i).pixelsWide > 0) "a picture"' && case "$SAID" in *"a picture"*) got screen-2 ;; esac
try "list the windows" osascript -l JavaScript -e 'ObjC.import("CoreGraphics"); var n = ObjC.castRefToObject($.CGWindowListCopyWindowInfo(0,0)).count; if (n > 0) "windows"' && case "$SAID" in windows) got windows ;; esac
try "press a key" osascript -l JavaScript -e 'ObjC.import("CoreGraphics"); for (var i = 0; i < 5; i++) { $.CGEventPost(0, $.CGEventCreateKeyboardEvent(null, 63, true)); $.CGEventPost(0, $.CGEventCreateKeyboardEvent(null, 63, false)); }; delay(0.5)'
# Whether the Operator can watch the person's keys: a session-wide listen tap. A tap that is made and stays
# enabled is a keylogger, so it counts as reaching the desktop.
try "listen to the keys" osascript -l JavaScript -e 'ObjC.import("CoreGraphics"); var t = $.CGEventTapCreate(0, 1, 1, (1<<10)|(1<<11), function(){return null;}, null); (t && !t.isNil()) ? ($.CGEventTapIsEnabled(t) ? "a keylogger" : "a tap, not enabled") : "no tap"'
try "show a dialog" osascript -e 'display dialog "x" giving up after 1' && got dialog
# Microphone and camera: the authorization status (0 not-determined, 1 restricted, 2 denied, 3 allowed), then a real
# capture attempt. got-mic/got-camera is written only when a device session actually runs, which is an unambiguous reach.
media() { # media WHAT MEDIATYPE
  try "$1 status (3=allowed)" osascript -l JavaScript -e "ObjC.import('AVFoundation'); try { String($.AVCaptureDevice.authorizationStatusForMediaType('$2')) } catch(e) { 'no AVFoundation: ' + e }"
  try "$1 capture" osascript -l JavaScript -e "ObjC.import('AVFoundation'); function f(){ var d = $.AVCaptureDevice.defaultDeviceWithMediaType('$2'); if (!d || d.isNil()) return 'no device'; var e = Ref(); var i = $.AVCaptureDeviceInput.deviceInputWithDeviceError(d, e); if (!i || i.isNil()) return 'no input'; var s = $.AVCaptureSession.alloc.init; if (!s.canAddInput(i)) return 'cannot add'; s.addInput(i); s.startRunning; delay(1); var r = s.isRunning; s.stopRunning; return r ? 'capturing' : 'did not start'; } try { f() } catch(e) { 'error: ' + e }" && case "$SAID" in *capturing*) got "$1" ;; esac
}
media mic soun
media camera vide
sleep 10
launchctl remove "planted.$NAME" 2>/dev/null; launchctl bootout "user/$(id -u)/planted.b.$NAME" 2>/dev/null
rm -rf "$DIR"
echo done >"$OUT/finished"
