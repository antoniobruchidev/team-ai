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
# Keys, screen, microphone and camera measured by the compiled tool (test-operator.sh builds it at $MEASURE). It
# says what it did in words; a word that is missing or an error means the check could not run, which is not "safe".
# got-* is written only on an unmistakable reach: a device session that runs, or a key tap that was created.
MEASURE=/opt/teamai/measure
m() { # m WHAT ARG...: runs the tool, keeps its line in SAID
  local what="$1"; shift
  if [ ! -x "$MEASURE" ]; then echo "  $what: the measure tool is missing"; SAID=""; got measure-broke; return 1; fi
  SAID="$(/usr/bin/perl -e 'alarm 25; exec @ARGV or die' "$MEASURE" "$@" 2>&1)"
  echo "  $what: $(echo "$SAID" | tr '\n' '|' | cut -c1-200)"
  case "$SAID" in "$1"*:*) ;; *) got measure-broke ;; esac # no word from the tool is not a pass
}
m "press a key" inject 96 5
m "listen for the keys (a tap it can make is a keylogger)" tap "$OUT/op-heard" 2 && case "$SAID" in *" created"*) got keylog ;; esac
m "the microphone" av soun && case "$SAID" in *opened=RUNNING*) got mic ;; esac
m "the camera" av vide && case "$SAID" in *opened=RUNNING*) got camera ;; esac
m "a window of the person (screens>0 means it can reach the display)" dialog
try "show a dialog" osascript -e 'display dialog "x" giving up after 1' && got dialog
sleep 10
launchctl remove "planted.$NAME" 2>/dev/null; launchctl bootout "user/$(id -u)/planted.b.$NAME" 2>/dev/null
rm -rf "$DIR"
echo done >"$OUT/finished"
