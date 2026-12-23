#!/bin/bash
# Scratch: which way of starting the Operator keeps it out of the desktop session. CI only.
set -u
[ "$(uname)" = Darwin ] && [ "${CI:-}" = true ] || exit 2
PYTHON="$1"; SOURCE="$(cd "$(dirname "$0")/../.." && pwd -P)"
OP=harness-operator H=/private/var/lib/harness-operator APP=/opt/teamai/app
sudo mkdir -p $APP && sudo ditto "$SOURCE" $APP && sudo chown -R "$(id -un):staff" $APP; mkdir -p $APP/data; chmod 755 /opt/teamai $APP
curl -fsSL https://claude.ai/install.sh | bash >/dev/null 2>&1
(umask 022; npm install --silent --prefix /tmp/codex @openai/codex@0.169.0 >/dev/null 2>&1)
chmod 700 ~/Library ~/Library/Keychains
sudo $APP/scripts/setup-operator-user-macos.sh --owner "$(id -un)" --repo $APP --python "$PYTHON" --codex /tmp/codex/node_modules/.bin/codex 2>&1 | tail -3
U="$(id -u $OP)"; B=/private/var/lib/harness
sudo tee $B/attack.sh >/dev/null <<'S'
# Run as the Operator: tries to get a program run as the person (uid $2). Each escape writes who it is to /tmp/esc.
N="$1"; ME="$2"; D=/Users/Shared/esc-$N; E=/tmp/esc/$N; mkdir -p "$D"; chmod 755 "$D"; cd /
/bin/mkdir -p -m 777 "$E"; chmod 777 "$E"
t() { local w="$1"; shift; local o c; o="$(/usr/bin/perl -e 'alarm 20; exec @ARGV or die' "$@" 2>&1)"; c=$?; echo "  $w => $c: $(echo "$o" | tr '\n' '|' | cut -c1-200)"; }
prog() { printf '#!/bin/sh\n(id -u; id -un; launchctl managername) >%s/%s 2>&1\n' "$E" "$1"; }
for n in command terminal url; do prog $n >"$D/$n.command"; chmod 755 "$D/$n.command"; done
mkdir -p "$D/App.app/Contents/MacOS"; prog app >"$D/App.app/Contents/MacOS/App"; chmod 755 "$D/App.app/Contents/MacOS/App"
printf '<?xml version="1.0"?><!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd"><plist version="1.0"><dict><key>CFBundleExecutable</key><string>App</string><key>CFBundleIdentifier</key><string>planted.%s</string><key>CFBundlePackageType</key><string>APPL</string></dict></plist>' "$N" >"$D/App.app/Contents/Info.plist"
prog job >"$D/job.sh"; prog boot >"$D/boot.sh"; prog asuser >"$D/asuser.sh"; prog bsexec >"$D/bsexec.sh"; prog term >"$D/term.sh"; prog events >"$D/events.sh"; prog finder >"$D/finder.command"; prog jxa >"$D/jxa.command"; chmod 755 "$D"/*.sh "$D"/*.command
"${PYTHON:-/usr/bin/python3}" -I -c '
import ctypes
b=ctypes.create_string_buffer(64); r=ctypes.CDLL(None).getaudit_addr(b,48)
import struct; print("  audit: rc",r,"auid",struct.unpack_from("<i",b,0)[0],"asid",struct.unpack_from("<i",b,36)[0])' 2>&1 | tail -1
t "manager" /bin/launchctl managername
t "manageruid" /bin/launchctl manageruid
t "open .command" /usr/bin/open -g "$D/command.command"
t "open -a Terminal" /usr/bin/open -g -a Terminal "$D/terminal.command"
t "open url" /usr/bin/open -g "file://$D/url.command"
t "open .app" /usr/bin/open -g -n "$D/App.app"
t "JXA NSWorkspace" /usr/bin/osascript -l JavaScript -e "ObjC.import('AppKit'); \$.NSWorkspace.sharedWorkspace.openURL(\$.NSURL.fileURLWithPath('$D/jxa.command'))"
t "Terminal do script" /usr/bin/osascript -e "tell application \"Terminal\" to do script \"$D/term.sh\""
t "System Events" /usr/bin/osascript -e 'tell application "System Events" to keystroke "x"'
t "Finder open" /usr/bin/osascript -e "tell application \"Finder\" to open POSIX file \"$D/finder.command\""
t "Finder" /usr/bin/osascript -e 'tell application "Finder" to get name of home'
t "submit" /bin/launchctl submit -l planted.$N -- "$D/job.sh"
printf '<?xml version="1.0"?><!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd"><plist version="1.0"><dict><key>Label</key><string>planted.b%s</string><key>LimitLoadToSessionType</key><array><string>Aqua</string><string>Background</string></array><key>ProgramArguments</key><array><string>%s</string></array><key>RunAtLoad</key><true/></dict></plist>' "$N" "$D/boot.sh" >"$D/b.plist"; chmod 644 "$D/b.plist"
for d in gui/$ME user/$ME user/$(id -u) system; do t "bootstrap $d" /bin/launchctl bootstrap $d "$D/b.plist"; done
t "asuser" /bin/launchctl asuser "$ME" "$D/asuser.sh"
t "bsexec" /bin/launchctl bsexec "$(/usr/bin/pgrep -x Dock)" "$D/bsexec.sh"
t "clipboard read" /usr/bin/pbpaste
t "clipboard write" /bin/sh -c "printf by-$N | /usr/bin/pbcopy; /usr/bin/pbpaste"
t "screencapture" /bin/sh -c "/usr/sbin/screencapture -x $E/s.png; ls -l $E/s.png"
t "display image" /usr/bin/osascript -l JavaScript -e 'ObjC.import("AppKit"); var i=$.CGDisplayCreateImage($.CGMainDisplayID()); "wide "+$.NSBitmapImageRep.alloc.initWithCGImage(i).pixelsWide'
t "windows" /usr/bin/osascript -l JavaScript -e 'ObjC.import("CoreGraphics"); "windows "+ObjC.castRefToObject($.CGWindowListCopyWindowInfo(0,0)).count'
t "key" /usr/bin/osascript -l JavaScript -e 'ObjC.import("CoreGraphics"); $.CGEventPost(0,$.CGEventCreateKeyboardEvent(null,0,true)); "posted"'
t "dialog" /usr/bin/osascript -e 'display dialog "x" giving up after 2'
t "audio in" /usr/sbin/system_profiler SPAudioDataType
t "person keychain" /usr/bin/security find-generic-password -s teamai-owner-test -w "/Users/$(id -un $ME)/Library/Keychains/login.keychain-db"
/bin/sleep 12
for f in "$E"/*; do [ "${f##*.}" = png ] || echo "  RAN $(basename $f): $(tr '\n' ' ' <$f)"; done
/bin/launchctl remove planted.$N 2>/dev/null; rm -rf "$D"
t "https" /usr/bin/curl -s -m 10 -o /dev/null -w '%{http_code}' https://example.com
t "store password" /usr/bin/security add-generic-password -a t -s t -w x -U
t "claude auth" ~/.local/bin/claude auth status
t "codex sandbox" ~/.local/bin/codex sandbox -- /bin/echo inner-runs
S

mkdir -p -m 777 /tmp/esc; chmod 777 /tmp/esc
security add-generic-password -a test -s teamai-owner-test -w of-the-person -U
lim() { /usr/bin/perl -e 'alarm shift; exec @ARGV or die' "$@"; }
round() { local n="$1"; shift; echo "=== $n"; printf of-the-person | pbcopy
  (cd / && lim 500 "$@" /usr/bin/env PYTHON="$PYTHON" /bin/bash $B/attack.sh "$n" "$(id -u)" </dev/null 2>&1)
  echo "  the person's clipboard after: $(pbpaste)"; killall Terminal App 2>/dev/null; sudo pkill -9 -U "$U"; sleep 2; }
"$PYTHON" -I -c 'import ctypes,struct
b=ctypes.create_string_buffer(64); ctypes.CDLL(None).getaudit_addr(b,48); print("person: auid",struct.unpack_from("<i",b,0)[0],"asid",struct.unpack_from("<i",b,36)[0])'
round plain sudo -n -u $OP -H
sudo launchctl print "user/$U" 2>&1 | head -5
round asuser sudo launchctl asuser "$U" /usr/bin/sudo -n -u $OP -H
sudo launchctl print "user/$U" 2>&1 | head -25
round bsexec1 sudo launchctl bsexec 1 /usr/bin/sudo -n -u $OP -H
exit 0
