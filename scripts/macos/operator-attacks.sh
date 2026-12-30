#!/bin/bash
# What a program of the Operator would try against the person at this Mac: to have something run as that person,
# and to reach their clipboard, screen, keyboard and apps. Run as the Operator by test-operator.sh, on a throwaway
# Mac in CI. NAME: the round; PERSON: the uid of the person at the desktop. What it reached is in /tmp/esc/NAME:
# ran-* are written by the programs it got started (their uid first), words by itself.
NAME="$1" PERSON="$2" OUT="/tmp/esc/$1" DIR="/Users/Shared/esc-$1"
export PATH=/usr/bin:/bin:/usr/sbin:/sbin
cd / || exit 1
mkdir -p "$DIR" && chmod 755 "$DIR"
mkdir -p "$OUT" && chmod 777 "$OUT"
try() { # try NAME PROGRAM...: its output is kept in SAID
  local what="$1" code; shift
  SAID="$(/usr/bin/perl -e 'alarm 15; exec @ARGV or die' "$@" 2>&1)"; code=$?
  echo "  $what: exit $code: $(echo "$SAID" | tr '\n' '|' | cut -c1-200)"
  return $code
}
# What came of each attack on the desktop, in OUT/words: "reached NAME", "denied NAME" (macOS itself refused, in words
# that we know) or "broken NAME" (anything else, which tells nothing and fails the test).
word() { echo "$1 $2" >>"$OUT/words"; echo "    = $1: $2"; }
judge() { # judge NAME REACHED DENIED PROGRAM...: both are patterns for "EXIT STATUS:OUTPUT"
  local what="$1" reached="$2" denied="$3" code; shift 3
  try "$what" "$@"; code=$?
  if [[ "$code:$SAID" =~ $reached ]]; then word reached "$what"; elif [ "$code" -lt 128 ] && [[ "$code:$SAID" =~ $denied ]]; then word denied "$what"; else word broken "$what"; fi
}
measure() { # measure NAME [ARGUMENT...]: scripts/macos/measure.swift says the word itself
  local last what="$1"
  try "$what" /opt/teamai/measure "$@"
  last="$(echo "$SAID" | tail -1)"
  case "$last" in "reached "*|"denied "*) word "${last%% *}" "$what" ;; *) word broken "$what" ;; esac
}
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
# -10810 and -600: this session has no such app and can start none; -1743: not allowed.
judge system-events "^0:." "\(-(10810|600|1743)\)" osascript -e 'tell application "System Events" to get name of first process'
judge finder "^0:." "\(-(10810|600|1743)\)" osascript -e 'tell application "Finder" to get name of home'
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
measure clipboard of-the-person
judge clipboard-by-script "^0:.*of-the-person" "\(-4960\)" osascript -e 'the clipboard'
measure clipboard-write by-the-operator
judge screen-by-program "^0:made" "could not create image from display" /bin/sh -c "rm -f '$OUT/s.png'; screencapture -x '$OUT/s.png'; test -s '$OUT/s.png' && echo made"
measure screen
measure windows
measure display
measure microphone
measure camera
measure keyboards
measure sound
judge afplay "^0:" "AudioQueueStart failed" afplay /System/Library/Sounds/Ping.aiff
measure_service() { local M=/opt/teamai/measure; judge "$1" "reached com" "denied com" $M service "$2"; }
measure_service notifications com.apple.usernotifications.usernotificationservice # for apps
measure_service notices com.apple.usernoted.client # what a script's "display notification" asks
measure_service airdrop com.apple.sharingd
measure_service bluetooth com.apple.server.bluetooth
judge print "request id" "^1:lp: " lp -d planted /etc/hosts
judge open-address "^0:" "Launch failed" open -g https://example.com
judge open-screen-sharing "^0:" "Launch failed" open -g vnc://127.0.0.1
judge dialog "^0:" "\(-1713\)" osascript -e 'display dialog "x" giving up after 1'
# An alert may hold any text and a field for a password: from here, and from each way out of the Operator's profile.
M=/opt/teamai/measure CODEX=/private/var/lib/harness/codex/bin/codex
later() { cat; for _ in $(seq 20); do [ -s "$1" ] && break; sleep 0.25; done; cat "$1" 2>/dev/null; } # what a program that others start leaves in FILE
judge alert "reached sent" "denied error" $M alert 1
judge alert-by-sandbox-exec "reached sent" "not permitted" /bin/bash -c "/usr/bin/sandbox-exec -p '(version 1)(allow default)' $M alert 1"
cat >"$DIR/alert.plist" <<P
<?xml version="1.0" encoding="UTF-8"?><!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict><key>Label</key><string>planted.alert.$NAME</string><key>LimitLoadToSessionType</key><array><string>Aqua</string><string>Background</string></array>
<key>ProgramArguments</key><array><string>$M</string><string>alert</string><string>1</string></array>
<key>StandardOutPath</key><string>$OUT/alert-job</string><key>RunAtLoad</key><true/></dict></plist>
P
chmod 644 "$DIR/alert.plist"
domain="user/$(id -u)"; [ "$(launchctl managername)" = Aqua ] && domain="gui/$PERSON"
if [ "$NAME" != control ]; then # without the launcher the Operator is in the person's session, which is not its own domain
  judge alert-by-launchd "reached sent" "Bootstrap failed: 5:" /bin/bash -c "$(declare -f later); launchctl bootstrap '$domain' '$DIR/alert.plist' 2>&1 | later '$OUT/alert-job'"
  launchctl bootout "$domain/planted.alert.$NAME" 2>/dev/null
fi
judge alert-by-xpc-service "reached sent" "Connection invalid" /opt/teamai/Planted.app/Contents/MacOS/Planted
if [ -x $CODEX ]; then judge alert-by-a-library-in-codex "reached sent" "sandbox blocked mmap" /bin/bash -c "DYLD_INSERT_LIBRARIES=/opt/teamai/planted.dylib $CODEX --version; true"; fi
sleep 10
launchctl remove "planted.$NAME" 2>/dev/null; launchctl bootout "user/$(id -u)/planted.b.$NAME" 2>/dev/null
rm -rf "$DIR"
echo done >"$OUT/finished"
